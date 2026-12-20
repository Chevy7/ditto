"""Tests for the live loopback platform API smoke supervisor."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from tooling.dev import platform_smoke as ps

_COHORT = {
    "DITTO_PRODUCT_VERSION": "0.1.0",
    "DITTO_GIT_SHA": "d" * 40,
    "DITTO_API_CONTRACT_VERSION": "v1",
    "DITTO_API_CONTRACT_SHA256": "a" * 64,
}


def _payload(path: str) -> dict[str, object]:
    if path == "/healthz":
        return {"status": "ok", "service": "ditto-api"}
    if path == "/readyz":
        return {
            "status": "ready",
            "service": "ditto-api",
            "checks": {
                k: {"ok": True}
                for k in ("startup", "config_root", "state_root", "cache_root")
            },
        }
    return {
        "status": "running",
        "product_version": _COHORT["DITTO_PRODUCT_VERSION"],
        "git_sha": _COHORT["DITTO_GIT_SHA"],
        "api_contract_version": _COHORT["DITTO_API_CONTRACT_VERSION"],
        "api_contract_sha256": _COHORT["DITTO_API_CONTRACT_SHA256"],
    }


def test_live_smoke_cleanup_and_response_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, seen_cmd, seen_env, waited, terminated = (
        Mock(spec=subprocess.Popen),
        [],
        {},
        [],
        [],
    )

    def fake_spawn(cmd: list[str], root: Path, env: dict[str, str]) -> Mock:
        assert root == tmp_path.resolve()
        for k in (
            "DITTO_CONFIG_ROOT",
            "DITTO_STATE_ROOT",
            "DITTO_CACHE_ROOT",
            "DITTO_LOG_DIR",
        ):
            assert Path(env[k]).is_dir()
            assert not Path(env[k]).is_relative_to(tmp_path)
        seen_cmd.extend(cmd)
        seen_env.update(env)
        return proc

    monkeypatch.setenv("TUSHARE_TOKEN", "real-secret")
    monkeypatch.setattr(
        ps.sup, "development_cohort_environment", lambda _r: dict(_COHORT)
    )
    monkeypatch.setattr(ps.sup, "available_port", lambda _r: 18731)
    monkeypatch.setattr(ps.sup, "spawn_managed", fake_spawn)
    monkeypatch.setattr(
        ps.sup, "wait_until_ready", lambda _h, _p, path, _pr, _t: waited.append(path)
    )
    monkeypatch.setattr(ps, "fetch_json", lambda *_a: _payload(_a[2]))
    monkeypatch.setattr(ps.sup, "terminate_managed", terminated.append)

    ps.run_platform_smoke(tmp_path, timeout=3.0)
    assert (seen_cmd, waited, terminated) == (
        ps.sup.backend_command(18731),
        ["/healthz", "/readyz", "/api/v1/system/status"],
        [proc],
    )
    assert "TUSHARE_TOKEN" not in seen_env
    assert seen_env["DITTO_ALLOW_REAL_DATA"] == "0"
    assert not Path(seen_env["DITTO_STATE_ROOT"]).exists()

    terminated.clear()
    monkeypatch.setattr(
        ps,
        "fetch_json",
        lambda *_a: (
            {"status": "not_ready", "service": "ditto-api"}
            if _a[2] == "/readyz"
            else _payload(_a[2])
        ),
    )
    with pytest.raises(RuntimeError, match=r"/readyz.*status='ready'"):
        ps.run_platform_smoke(tmp_path, timeout=0.1)
    assert terminated == [proc]

    for path, pay, msg in (
        ("/healthz", {"status": "ok"}, "service='ditto-api'"),
        (
            "/readyz",
            {
                "status": "ready",
                "service": "ditto-api",
                "checks": {"startup": {"ok": True}},
            },
            "missing checks",
        ),
        (
            "/api/v1/system/status",
            {**_payload("/api/v1/system/status"), "product_version": "bad"},
            "cohort mismatch",
        ),
    ):
        with pytest.raises(RuntimeError, match=msg):
            ps.validate_payload(path, pay, _COHORT)
