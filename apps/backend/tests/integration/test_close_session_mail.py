"""Exercise the close mail path against a real local SMTP listener."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from importlib.resources import files
from pathlib import Path
from socketserver import StreamRequestHandler, TCPServer
from threading import Thread

from ditto_apps.jobs.close_mail import notify_close_session, read_close_mail
from ditto_apps.jobs.close_session import CloseSessionEvidence
from ditto_apps.models.close_session import CloseMailEvent
from ditto_platform.services.notification.config import NotificationSettings
from ditto_platform.services.notification.template import TemplateEngine


def test_close_notice_is_persisted_and_sent_once_per_event(tmp_path: Path) -> None:
    received: list[bytes] = []

    class SMTPHandler(StreamRequestHandler):
        def handle(self) -> None:
            self.wfile.write(b"220 local test\r\n")
            for line in self.rfile:
                verb = line.partition(b" ")[0].strip().upper()
                if verb == b"DATA":
                    self.wfile.write(b"354 end with dot\r\n")
                    body = iter(self.rfile.readline, b".\r\n")
                    received.append(b"".join(body))
                if verb == b"QUIT":
                    self.wfile.write(b"221 bye\r\n")
                    return
                self.wfile.write(b"250 OK\r\n")

    day = date(2026, 11, 19)
    next_day = day + timedelta(days=1)
    with TCPServer(("127.0.0.1", 0), SMTPHandler) as server:
        listener = Thread(target=server.serve_forever, daemon=True)
        listener.start()
        try:
            settings = NotificationSettings(
                email_smtp_host="127.0.0.1",
                email_smtp_port=server.server_address[1],
                email_to="close@example.test",
            )
            templates = TemplateEngine(
                [Path(str(files("ditto_apps.registry.infra.notification_templates")))]
            )

            def send(
                event: CloseMailEvent,
                trade_date: date = day,
                *,
                config: NotificationSettings = settings,
            ) -> str:
                with CloseSessionEvidence(tmp_path).lock(trade_date, lane="notice"):
                    return notify_close_session(
                        tmp_path,
                        trade_date,
                        event,
                        gaps=("stock_daily",) if event == "overdue" else (),
                        settings=config,
                        templates=templates,
                    ).status

            with ThreadPoolExecutor(max_workers=2) as pool:
                assert (
                    list(pool.map(send, ("overdue", "overdue")))
                    == ["smtp_accepted"] * 2
                )
            assert send("recovered") == "smtp_accepted"
            assert send("recovered") == "smtp_accepted"
            unconfigured = NotificationSettings()
            receipt = send("overdue", next_day, config=unconfigured)
            before_retry = read_close_mail(tmp_path, next_day, "overdue")
            assert receipt == "not_configured"
            assert before_retry is not None
            assert before_retry.status == receipt
            assert send("overdue", next_day, config=unconfigured) == receipt
            assert read_close_mail(tmp_path, next_day, "overdue") == before_retry
            assert send("overdue", next_day) == "smtp_accepted"
            assert send("overdue", next_day) == "smtp_accepted"
        finally:
            server.shutdown()
            listener.join()

    expected: tuple[tuple[date, CloseMailEvent], ...] = (
        (day, "overdue"),
        (day, "recovered"),
        (next_day, "overdue"),
    )
    assert len(received) == len(expected)
    for (trade_date, event), body in zip(expected, received, strict=True):
        receipt = read_close_mail(tmp_path, trade_date, event)
        assert receipt is not None
        assert receipt.status == "smtp_accepted"
        assert receipt.message_id.encode() in body
