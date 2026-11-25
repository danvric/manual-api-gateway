"""pytest 全局配置：在 import server 之前固定好环境变量。"""

import os
import sys
import tempfile

os.environ["MAG_AUTO_REPLY"] = "这是 pytest 的自动回复。"
os.environ["MAG_LOG_DIR"] = tempfile.mkdtemp(prefix="mag-test-logs-")
os.environ["MAG_STREAM_CHUNK"] = "8"
os.environ["MAG_HEARTBEAT"] = "0.05"
os.environ["MAG_REPLY_END"] = "."
os.environ["MAG_EMBED_DIM"] = "1536"
# 测试里默认走终端模式（文件轮询会挂住用例）
os.environ["MAG_REPLY_MODE"] = "terminal"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pytest  # noqa: E402

import server  # noqa: E402


@pytest.fixture()
def client():
    server.app.config.update(TESTING=True)
    with server.app.test_client() as c:
        yield c


@pytest.fixture()
def log_file(tmp_path, monkeypatch):
    """把日志目录切到临时目录，避免测试污染真实 logs/。"""
    monkeypatch.setattr(server, "LOG_DIR", str(tmp_path))
    path = tmp_path / "requests.jsonl"
    return path
