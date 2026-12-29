import page from './form.html';
import verification from './verify.html';
import browser from '../dist/browser.bundle.txt';
import video from '../dist/video.bundle.txt';
import { createWorker } from './worker.mjs';

export default createWorker({ page, verification, browser, video });
