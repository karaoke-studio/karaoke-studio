"""PyMSS 去 HTTP 桥接：脚本形态与引擎接口。

真实环境上的端到端验证在开发期单独跑过（catalog 326 条、配置解析、真实分离）；
这里覆盖不依赖安装的部分。
"""

from __future__ import annotations

import inspect
import io
import json
import threading
from types import SimpleNamespace

import pytest

from krok_helper.audio_processing.separation.client import PyMSSClient
from krok_helper.audio_processing.separation.pymss_service import (
    PyMSSBridgeEngine,
    PyMSSWorker,
    write_bridge,
)


class TestBridgeScript:
    def test_written_into_our_own_workdir(self, tmp_path) -> None:
        path = write_bridge(tmp_path / "work")
        assert path.parent == tmp_path / "work"
        assert path.name == "pymss_bridge.py"

    def test_source_is_valid_python(self, tmp_path) -> None:
        path = write_bridge(tmp_path / "work")
        compile(path.read_text(encoding="utf-8"), str(path), "exec")

    def test_protocol_is_isolated_from_pymss_logging(self, tmp_path) -> None:
        source = write_bridge(tmp_path / "work").read_text(encoding="utf-8")
        assert "_protocol = sys.stdout" in source
        assert "sys.stdout = sys.stderr" in source

    def test_uses_the_public_separator_class(self, tmp_path) -> None:
        """比补丁 pymss.server.app._run_separation_sync（私有）耦合更小。"""
        source = write_bridge(tmp_path / "work").read_text(encoding="utf-8")
        assert "from pymss import MSSeparator" in source
        assert "_run_separation_sync" not in source

    def test_covers_catalog_and_download_actions(self, tmp_path) -> None:
        """不起 HTTP 后，目录与下载也要由桥接承担。"""
        source = write_bridge(tmp_path / "work").read_text(encoding="utf-8")
        assert '"catalog": _catalog' in source
        assert '"download": _download' in source

    def test_writes_the_requested_stem_plus_declared_extras(self, tmp_path) -> None:
        """只落被请求的轨，外加同批任务要、且模型确实声明了的轨。"""
        source = write_bridge(tmp_path / "work").read_text(encoding="utf-8")
        assert "store_dirs = {stem: output_dir}" in source
        assert "extra_stem in instruments" in source
        assert '"extras": extras' in source

    def test_rejects_a_stem_the_model_does_not_declare(self, tmp_path) -> None:
        source = write_bridge(tmp_path / "work").read_text(encoding="utf-8")
        assert "instruments" in source and "没有名为" in source

    def test_progress_is_throttled(self, tmp_path) -> None:
        source = write_bridge(tmp_path / "work").read_text(encoding="utf-8")
        assert "0.005" in source and "0.3" in source

    def test_rewrite_is_idempotent(self, tmp_path) -> None:
        work = tmp_path / "work"
        first = write_bridge(work).read_text(encoding="utf-8")
        assert write_bridge(work).read_text(encoding="utf-8") == first


class _ReadyFakeProcess:
    """过 ``_await_ready`` 的假进程：先活着报 ready，之后 poll 报退出便于 stop。"""

    def __init__(self) -> None:
        import io

        self.stdin = io.StringIO()
        self.stdout = io.StringIO('{"event": "ready"}\n')
        self._polls = 0

    def poll(self):
        self._polls += 1
        return None if self._polls == 1 else 0

    def wait(self, timeout=None):
        return 0


class TestWorkerProxyEnv:
    """桥接进程承载模型下载（modelscope / huggingface），环境必须由工作台代理设置生成。"""

    def _start_worker(self, tmp_path, popen):
        python = tmp_path / "python.exe"
        python.write_bytes(b"")
        worker = PyMSSWorker.start(
            str(python),
            tmp_path / "work",
            model_dir=str(tmp_path / "models"),
            popen_factory=popen,
            ready_timeout=2.0,
        )
        worker.stop(force=True)
        return worker

    def test_oversized_bridge_log_is_rotated_before_start(self, monkeypatch, tmp_path) -> None:
        from krok_helper.audio_processing.separation import pymss_service

        monkeypatch.setattr(pymss_service, "WORKER_LOG_MAX_BYTES", 16)
        log = tmp_path / "work" / "pymss-bridge.log"
        log.parent.mkdir(parents=True)
        log.write_text("x" * 32, encoding="utf-8")

        self._start_worker(tmp_path, lambda args, **kwargs: _ReadyFakeProcess())

        assert (log.parent / "pymss-bridge.log.1").read_text(encoding="utf-8") == "x" * 32
        assert "x" * 32 not in log.read_text(encoding="utf-8")

    def test_env_carries_workbench_proxy(self, monkeypatch, tmp_path) -> None:
        from krok_helper import network
        from krok_helper.settings import AppSettings

        monkeypatch.setattr(network, "read_system_proxy", lambda: None)
        app = AppSettings(updater={"proxy": {"mode": "manual", "manual_url": "127.0.0.1:7890"}})
        monkeypatch.setattr(network, "load_current_app_settings", lambda: app)

        captured = {}

        def fake_popen(args, **kwargs):
            captured.update(kwargs)
            return _ReadyFakeProcess()

        self._start_worker(tmp_path, fake_popen)

        env = captured["env"]
        assert env["HTTP_PROXY"] == "http://127.0.0.1:7890"
        assert env["https_proxy"] == "http://127.0.0.1:7890"
        assert env["PYMSS_MODEL_DIR"] == str(tmp_path / "models")

    def test_env_strips_proxy_keys_in_off_mode(self, monkeypatch, tmp_path) -> None:
        from krok_helper import network
        from krok_helper.settings import AppSettings

        monkeypatch.setenv("HTTP_PROXY", "http://leak:1")
        monkeypatch.setenv("all_proxy", "http://leak:1")
        app = AppSettings(updater={"proxy": {"mode": "off", "manual_url": ""}})
        monkeypatch.setattr(network, "load_current_app_settings", lambda: app)

        captured = {}

        def fake_popen(args, **kwargs):
            captured.update(kwargs)
            return _ReadyFakeProcess()

        self._start_worker(tmp_path, fake_popen)

        env = captured["env"]
        assert all(key not in env for key in network.PROXY_ENV_KEYS)


class TestRemoteConfigFetch:
    def test_remote_config_fetch_uses_workbench_proxy_opener(self, monkeypatch) -> None:
        from krok_helper import network

        opened = []

        class _Response:
            def read(self):
                return b"model: ok"

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class _Opener:
            def open(self, request, timeout=None):
                url = request.full_url if hasattr(request, "full_url") else request
                opened.append((url, timeout))
                return _Response()

        monkeypatch.setattr(
            network, "build_urllib_opener_for_current_settings", lambda: _Opener()
        )

        class _Worker:
            def request(self, payload, on_progress=None):
                return {
                    "pymss": {
                        "files": [
                            {
                                "role": "config",
                                "relpath": "model/config.yaml",
                                "exists": False,
                                "remote_url": "https://example.invalid/config.yaml",
                            }
                        ]
                    }
                }

        engine = PyMSSBridgeEngine(_Worker())
        assert engine.model_config_text("model-x") == "model: ok"
        assert opened and opened[0][0] == "https://example.invalid/config.yaml"


class TestEngineIsADropInForTheHttpClient:
    """后端只用到 client 的 8 个方法；桥接引擎同名同形才能少改调用点。"""

    _SHARED = (
        "health",
        "catalog_model",
        "catalog_models",
        "model_config_text",
        "download_model",
        # 漏了这个，「使用已有 PyMSS」的能力检测会直接抛 AttributeError。
        "capability_checks",
    )

    def test_shares_the_client_method_names(self) -> None:
        for name in self._SHARED:
            assert hasattr(PyMSSClient, name), f"客户端应有 {name}"
            assert hasattr(PyMSSBridgeEngine, name), f"桥接引擎缺少 {name}"

    def test_replaces_pcm_upload_with_a_file_path_call(self) -> None:
        """separate_pcm 正是要去掉的整段 PCM 传输，桥接改走文件路径。"""
        assert hasattr(PyMSSClient, "separate_pcm")
        assert not hasattr(PyMSSBridgeEngine, "separate_pcm")
        assert hasattr(PyMSSBridgeEngine, "separate_file")

        signature = inspect.signature(PyMSSBridgeEngine.separate_file)
        for expected in ("model", "stem", "input_path", "output_dir"):
            assert expected in signature.parameters

    def test_capability_checks_never_touches_http(self) -> None:
        """桥接模式没有端点可查，检查项必须换成真正决定能否干活的东西。"""
        source = inspect.getsource(PyMSSBridgeEngine.capability_checks)
        assert "endpoint" not in source.lower()
        assert "推理与模型目录" in source

    def test_capability_checks_reports_a_dead_worker_instead_of_raising(self) -> None:
        class _Worker:
            running = False

        rows = PyMSSBridgeEngine(_Worker()).capability_checks()
        assert rows and not rows[0][1]

    def test_capability_checks_does_not_recheck_the_version(self) -> None:
        """pymss 包没有 __version__，版本由调用方直接问解释器；在这里再查只会假失败。"""
        source = inspect.getsource(PyMSSBridgeEngine.capability_checks)
        assert "pymss_version" not in source

    def test_health_reflects_the_worker_state(self) -> None:
        class _Worker:
            running = False

        engine = PyMSSBridgeEngine(_Worker())
        assert engine.health()["status"] == "down"
        _Worker.running = True
        assert PyMSSBridgeEngine(_Worker()).health()["status"] == "ok"


class TestCancellation:
    def test_force_stop_skips_the_graceful_handshake(self) -> None:
        """推理不可中断，桥接不会读 stdin，礼貌关闭只会白等一个超时。"""
        source = inspect.getsource(PyMSSWorker.stop)
        assert "force" in source
        assert "if not force" in source


@pytest.mark.parametrize('device,backend,expected', [
    ('mps', 'mlx_full', 'Apple GPU（MLX）'),
    ('mps', 'torch', 'Apple GPU（MPS）'),
    ('cpu', 'torch', 'CPU'),
    ('cuda:0', 'torch', 'cuda:0'),
])
def test_bridge_reports_loaded_backend_including_mlx_fallback(tmp_path, monkeypatch, device, backend, expected):
    # Execute the generated sidecar, with EOF on stdin so its command loop exits.
    monkeypatch.setattr('sys.stdin', io.StringIO(''))
    monkeypatch.setattr('sys.stdout', io.StringIO())
    namespace = {}
    exec(write_bridge(tmp_path).read_text(encoding='utf-8'), namespace)
    messages = []
    namespace['_reply'] = messages.append
    separator = SimpleNamespace(device=device, model=SimpleNamespace(mps_model_backend=backend))
    namespace['_report_device'](separator)
    assert messages[-1]['device'] == expected
    if backend == 'mlx_full':
        separator.model.mps_model_backend = 'torch'
        namespace['_report_device'](separator)
        assert messages[-1]['device'] == 'Apple GPU（MPS）'


def test_device_event_reaches_callback_and_health_without_extra_request():
    events = [dict(event='device', device='Apple GPU（MLX）'),
              dict(event='done', ok=True, path='/output.wav')]
    process = SimpleNamespace(poll=lambda:None, stdin=io.StringIO(),
                              stdout=io.StringIO('\n'.join(map(json.dumps, events))+'\n'))
    worker = PyMSSWorker(process, io.StringIO(), threading.Lock())
    engine = PyMSSBridgeEngine(worker)
    assert engine.health()['device'] == '待模型加载后确认'
    devices = []
    result = engine.separate_file(model='test', stem='vocals', input_path='/input.wav',
                                  output_dir='/', on_device=devices.append)
    assert result == '/output.wav'
    assert devices == ['Apple GPU（MLX）']
    assert engine.health()['device'] == devices[-1]
    process.poll = lambda:1
    assert engine.health()['device'] == '待模型加载后确认'


class TestBridgeServiceProcessDropsIn:
    """服务对象也要与 ManagedServiceProcess 同形，start_service 那条路才不用改。"""

    def test_shares_the_managed_service_shape(self) -> None:
        from krok_helper.audio_processing.separation.pymss_service import (
            BridgeServiceProcess,
        )
        from krok_helper.audio_processing.separation.service import (
            ManagedServiceProcess,
        )

        # 后端只用到这四项
        for name in ("client", "running", "stop", "port"):
            assert hasattr(ManagedServiceProcess, name) or name in getattr(
                ManagedServiceProcess, "__annotations__", {}
            )
            assert hasattr(BridgeServiceProcess, name) or name in getattr(
                BridgeServiceProcess, "__annotations__", {}
            ), f"桥接服务对象缺少 {name}"

    def test_start_signature_matches_the_factory_call(self) -> None:
        """_service_factory.start(...) 的关键字必须都能接住。"""
        from krok_helper.audio_processing.separation.pymss_service import (
            BridgeServiceProcess,
        )

        signature = inspect.signature(BridgeServiceProcess.start)
        for expected in (
            "executable",
            "model_dir",
            "user_models_path",
            "source",
            "device",
            "startup_timeout",
            "cancelled",
            "popen_factory",
        ):
            assert expected in signature.parameters, f"缺少参数 {expected}"

    def test_backend_defaults_to_the_bridge(self) -> None:
        from krok_helper.audio_processing.separation.pymss_service import (
            BridgeServiceProcess,
        )
        from krok_helper.audio_processing.separation.real_backend import (
            RealSeparationBackend,
        )

        default = inspect.signature(RealSeparationBackend.__init__).parameters[
            "service_factory"
        ].default
        assert default is BridgeServiceProcess

    def test_pipeline_takes_the_file_path_branch(self) -> None:
        """有 separate_file 就走文件路径，跳过 PCM 传输、ZIP 与中间缓存。"""
        from krok_helper.audio_processing.separation.real_backend import (
            RealSeparationBackend,
        )

        source = inspect.getsource(RealSeparationBackend._start_pipeline)
        assert 'hasattr(client, "separate_file")' in source
        assert "client.separate_file(" in source


class _ScriptedProcess:
    """按脚本吐协议行的假桥接进程；stdout 读完即视为进程退出。"""

    def __init__(self, lines: list[dict], returncode: int | None = None) -> None:
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(json.dumps(item) + "\n" for item in lines))
        self.returncode = returncode

    def poll(self):
        # 提交任务时进程还活着；读到 EOF 后由 wait 给出退出码。
        return None

    def wait(self, timeout=None):
        return self.returncode


class TestSharedStemProtocol:
    def _worker(self, process, log_path=None) -> PyMSSWorker:
        return PyMSSWorker(
            process=process, log_stream=None, _lock=threading.Lock(), log_path=log_path
        )

    def test_engine_forwards_extra_stems_and_collects_extras(self, tmp_path) -> None:
        process = _ScriptedProcess(
            [
                {"event": "progress", "id": 1, "done": 1.0, "total": 2.0},
                {
                    "event": "done",
                    "id": 1,
                    "ok": True,
                    "path": "C:/out/song_vocals.wav",
                    "extras": {"other": "C:/shared/song_other.wav"},
                },
            ]
        )
        engine = PyMSSBridgeEngine(self._worker(process))
        extras: dict = {}
        path = engine.separate_file(
            model="inst_v1e",
            stem="vocals",
            input_path="C:/in/song.wav",
            output_dir="C:/out",
            extra_stems={"other": "C:/shared"},
            extras_out=extras,
        )
        job = json.loads(process.stdin.getvalue())
        assert job["extra_stems"] == {"other": "C:/shared"}
        assert path == "C:/out/song_vocals.wav"
        assert extras == {"other": "C:/shared/song_other.wav"}

    def test_engine_omits_extra_stems_when_none_are_wanted(self) -> None:
        process = _ScriptedProcess(
            [{"event": "done", "id": 1, "ok": True, "path": "C:/out/song_vocals.wav"}]
        )
        engine = PyMSSBridgeEngine(self._worker(process))
        engine.separate_file(
            model="inst_v1e", stem="vocals", input_path="C:/in/song.wav", output_dir="C:/out"
        )
        assert "extra_stems" not in json.loads(process.stdin.getvalue())

    def test_early_exit_reports_code_and_log_tail(self, tmp_path) -> None:
        """进程中途退出（例如 CPU 推理内存不足）时，报错要直接带上原因。"""
        log_path = tmp_path / "pymss-bridge.log"
        log_path.write_text(
            "Processing audio chunks:  40%|####      | 4/10\r"
            "Traceback (most recent call last):\n"
            "RuntimeError: DefaultCPUAllocator: not enough memory\n",
            encoding="utf-8",
        )
        process = _ScriptedProcess([], returncode=3221225477)
        engine = PyMSSBridgeEngine(self._worker(process, log_path))
        with pytest.raises(RuntimeError) as caught:
            engine.separate_file(
                model="inst_v1e", stem="vocals", input_path="C:/in/song.wav", output_dir="C:/out"
            )
        from krok_helper.messages import exception_message

        message = exception_message(caught.value)
        assert "3221225477" in message
        assert "not enough memory" in message
        assert "%|" not in message, "tqdm 进度条不应挤掉真正的报错"
        assert str(log_path) in message
