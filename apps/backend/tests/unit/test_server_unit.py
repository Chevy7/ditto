"""Fork-safe API server entrypoint tests."""

from ditto_apps import server


def test_server_preloads_secrets_before_granian(monkeypatch) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        server,
        "preload_runtime_secrets",
        lambda: events.append("preload"),
    )
    monkeypatch.setattr(
        server,
        "granian_entrypoint",
        lambda: events.append("serve"),
    )

    server.main()

    assert events == ["preload", "serve"]


def test_server_rejects_multi_worker_flags_and_env_fail_closed(
    monkeypatch,
    capsys,
) -> None:
    import sys

    import pytest

    called: list[str] = []
    monkeypatch.setattr(server, "preload_runtime_secrets", lambda: called.append("p"))
    monkeypatch.setattr(server, "granian_entrypoint", lambda: called.append("g"))

    for bad_argv, bad_env in (
        (["ditto-server", "ditto_apps.main:app", "--workers", "2"], None),
        (["ditto-server", "ditto_apps.main:app", "--workers=4"], None),
        (["ditto-server", "ditto_apps.main:app", "--workers", "0"], None),
        (["ditto-server", "ditto_apps.main:app", "--workers", "abc"], None),
        (["ditto-server", "ditto_apps.main:app"], "2"),
    ):
        monkeypatch.setattr(sys, "argv", bad_argv)
        if bad_env is None:
            monkeypatch.delenv("GRANIAN_WORKERS", raising=False)
        else:
            monkeypatch.setenv("GRANIAN_WORKERS", bad_env)
        with pytest.raises(SystemExit) as exc_info:
            server.main()
        assert exc_info.value.code == 2
        assert "single-worker" in capsys.readouterr().err
        assert called == []

    # Valid --workers 1 passes and delegates to preload + granian
    monkeypatch.delenv("GRANIAN_WORKERS", raising=False)
    monkeypatch.setattr(
        sys, "argv", ["ditto-server", "ditto_apps.main:app", "--workers", "1"]
    )
    server.main()
    assert called == ["p", "g"]
