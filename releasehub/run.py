"""Process entry point."""

from __future__ import annotations

import logging
import signal
import sys
import threading

from .app import create_app
from .config import Config
from .server import make_server
from .version import APP_NAME, APP_NAME_CN, VERSION


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


def main() -> int:
    config = Config.from_env()
    _configure_logging(config.log_level)
    logger = logging.getLogger("releasehub")
    app = create_app(config)
    server = None
    try:
        server = make_server(app)
    except OSError as exc:
        logger.error("无法监听 %s:%s：%s", config.host, config.port, exc)
        app.close()
        return 1

    def shutdown(signum: int, frame: object) -> None:
        logger.info("收到信号 %s，正在停止服务...", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    print(
        f"\n  {APP_NAME} {APP_NAME_CN} v{VERSION}\n"
        f"  Web UI : http://<设备IP>:{config.port}\n"
        f"  数据目录: {app.data_dir}\n"
        f"  访问控制: {'已关闭（AUTH_DISABLED）' if app.auth_disabled else '已启用'}\n",
        flush=True,
    )
    if app.initial_password:
        print(
            f"  ** 首次启动管理员密码: {app.initial_password} **\n"
            "  ** 请登录后在“设置 -> 安全”中修改 **\n",
            flush=True,
        )
    if app.auth_disabled:
        logger.warning("访问控制已关闭，任何能访问端口的人都可以修改配置")

    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        try:
            server.server_close()
        finally:
            app.close()
    logger.info("服务已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
