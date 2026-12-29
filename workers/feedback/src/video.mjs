/*! Includes Mediabunny 1.66.8 (MPL-2.0). Source: https://registry.npmjs.org/mediabunny/-/mediabunny-1.66.8.tgz */
// Dedicated browser worker. Loaded only for oversized MP4s, with network access
// blocked by its own CSP. The caller terminates the worker on completion or cancel.
import {
  BlobSource, BufferTarget, Conversion, Input, MP4, Mp4OutputFormat, Output, Quality, canEncodeAudio,
} from 'mediabunny';

const open = file => new Input({ source: new BlobSource(file), formats: [MP4] });

function dimensions(width, height, fps, ratio, kbps) {
  // Follow feedback_video.py: preserve modest reductions, then cap by the
  // available bits per second, without upscaling or stretching portrait clips.
  const result = { fit: 'contain', allowTransformationMetadata: false };
  let scale = 1;
  if (ratio > 2) {
    const cap = ratio <= 4 && kbps >= 5000 ? 60 : 30;
    if (fps > cap) result.frameRate = cap;
    const [, edge] = [[16000, 2160], [6000, 1440], [2500, 1080], [900, 720], [350, 480], [0, 360]]
      .find(([minimum]) => kbps >= minimum);
    scale = Math.min(1, edge / Math.min(width, height), edge * 16 / 9 / Math.max(width, height));
  }
  result.width = Math.floor(width * scale / 2) * 2;
  result.height = Math.floor(height * scale / 2) * 2;
  return result;
}

async function checkCopy(copy, tracks) {
  const output = open(copy);
  try {
    const actual = [await output.getPrimaryVideoTrack(), await output.getPrimaryAudioTrack()];
    for (const [i, track] of tracks.entries()) {
      if (!actual[i]) throw new Error();
      const duration = await actual[i].computeDuration();
      if (!(duration > 0 && duration + 0.5 >= await track.computeDuration())) throw new Error();
    }
  } finally {
    output.dispose();
  }
}

async function compress(file, budget) {
  if (!self.VideoEncoder || !self.VideoDecoder) throw new Error('compression_unsupported');
  const input = open(file);
  try {
    const video = await input.getPrimaryVideoTrack();
    const audio = await input.getPrimaryAudioTrack();
    if (!video) throw new Error();
    const tracks = audio ? [video, audio] : [video];
    const seconds = await input.computeDuration(tracks);
    if (!Number.isFinite(seconds) || seconds <= 0) throw new Error();
    const width = await video.getDisplayWidth(), height = await video.getDisplayHeight();
    const fps = (await video.computePacketStats(120)).averagePacketRate;
    const total = Math.floor(budget * 8 * .94 / seconds / 1000);
    let audioKbps = 0, audioOptions;
    if (audio) {
      audioKbps = total >= 2000 ? 160 : total >= 600 ? 96 : 48;
      const quality = new Quality({ bitrate: audioKbps * 1000 });
      const codec = await audio.getCodec();
      const original = Math.ceil((await audio.computePacketStats(200)).averageBitrate / 1000);
      // AAC passthrough also works on systems without an AAC encoder.
      if (codec === 'aac' && (original <= audioKbps || !await canEncodeAudio('aac', { quality }))) {
        audioKbps = original;
      } else {
        audioOptions = { codec: 'aac', numberOfChannels: 2, quality };
      }
    }
    let kbps = Math.min(400000, total - audioKbps);
    for (let attempt = 0; attempt < 2; attempt++) {
      if (!(kbps >= 96)) break;
      const target = new BufferTarget();
      const output = new Output({ format: new Mp4OutputFormat({ fastStart: false }), target });
      const ratio = file.size / budget * (attempt ? 1.5 : 1);
      const conversion = await Conversion.init({
        input, output, tracks: 'primary', tags: {}, showWarnings: false,
        video: { codec: 'avc', quality: new Quality({ bitrate: kbps * 1000, bitrateMode: 'constant' }),
          ...dimensions(width, height, fps, ratio, kbps) },
        audio: audioOptions,
      });
      if (!conversion.isValid || !tracks.every(t => conversion.utilizedTracks.includes(t))) {
        throw new Error('compression_unsupported');
      }
      let last = -1, oversized = false;
      conversion.onProgress = value => {
        const percent = Math.min(99, Math.floor(value * 100));
        if (percent !== last) self.postMessage({ percent, attempt });
        last = percent;
      };
      // Bound memory even when an encoder ignores the requested bitrate.
      target.on('write', ({ end }) => {
        if (end > budget * 1.25 && !oversized) {
          oversized = true;
          void conversion.cancel();
        }
      });
      try {
        await conversion.execute();
      } catch (error) {
        if (!oversized) throw error;
      }
      if (!oversized && target.buffer.byteLength <= budget) {
        const copy = new Blob([target.buffer], { type: 'video/mp4' });
        await checkCopy(copy, tracks);
        return copy;
      }
      kbps = Math.floor(kbps * (oversized ? .45 : .7 * budget / target.buffer.byteLength));
    }
    throw new Error('compression_limit');
  } finally {
    input.dispose();
  }
}

self.onmessage = async ({ data }) => {
  try {
    self.postMessage({ copy: await compress(data.file, data.budget) });
  } catch (error) {
    const code = ['compression_limit', 'compression_unsupported'].includes(error.message)
      ? error.message : 'compression_failed';
    self.postMessage({ error: code });
  }
};
