"""dev-loop CLI 的 injectable 依赖工厂。"""

from __future__ import annotations

import logging
import socket
from pathlib import Path
from urllib.parse import urlparse

from auto_engineering.config.runtime_config import RuntimeConfig, get_default_config

_logger = logging.getLogger("auto_engineering.cli.dev_loop")


def build_injectables(
    root: Path,
    environ_or_config: RuntimeConfig | None = None,
    injectables: dict | None = None,
) -> dict:
    """创建 --init 与 --tick 共用的依赖，可由调用方逐项覆盖。"""
    from auto_engineering.context.offloading import ContextOffloader

    if environ_or_config is None:
        cfg = get_default_config()
    else:
        if not isinstance(environ_or_config, RuntimeConfig):
            raise TypeError("environ_or_config 必须是 RuntimeConfig")
        cfg = environ_or_config

    context_offloader = ContextOffloader(root / ".ae-state" / "offload")
    tracer = None
    otlp_endpoint = cfg.otlp_endpoint
    if otlp_endpoint:
        try:
            parsed = urlparse(otlp_endpoint)
            host = parsed.hostname or "localhost"
            port = parsed.port or 4317
            with socket.create_connection((host, port), timeout=2):
                pass
        except (TimeoutError, OSError, ValueError):
            _logger.warning("OTLP collector %s 不可达 — tracing 已降级为 NoOp", otlp_endpoint)
            _logger.warning("  运行 ae doctor --setup-observability 启动 collector")
        from auto_engineering.observability.tracing import setup_tracing

        tracer = setup_tracing(service_name="auto-engineering", otlp_endpoint=otlp_endpoint)

    audit_logger = None
    if cfg.audit_log_enabled:
        from auto_engineering.observability.audit_log import AuditLogger

        audit_log_dir = cfg.audit_log_dir or str(root / ".ae-state" / "audit")
        audit_logger = AuditLogger(Path(audit_log_dir))

    from auto_engineering.context.summarization import SessionSummarizer

    session_summarizer = SessionSummarizer(llm_provider=None)
    result = {
        "context_offloader": context_offloader,
        "session_summarizer": session_summarizer,
        "tracer": tracer,
        "audit_logger": audit_logger,
    }
    if injectables:
        result.update(injectables)
    return result
