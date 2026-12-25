"""Required-suite evidence fails closed on missing, duplicated, or skipped proof."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import tooling.quality.required_suite_evidence as rse
from tooling.quality.required_suite_evidence import (
    EvidenceError,
    compute_remaining_required_nodes,
    load_marker_dump,
    main,
    missing_class_prefixes,
    missing_required_files,
    required_from_dump,
    run_checks,
    run_junit_file_checks,
    verified_passed_nodeids,
    verify_combined_required_suite_evidence,
    verify_junit_report,
)

_CONF = "apps/backend/tests/contract/test_conformance.py"
_DUMP = {
    "a/test_pure.py::test_one": ["unit"],
    "a/test_pit.py::test_pit_edge": ["pit"],
    "a/test_pit_capacity.py::test_capacity_pit": ["pit", "capacity"],
    f"{_CONF}::test_conforms[/healthz]": ["integration"],
    "a/test_serial.py::test_slow_lane": ["integration", "serial"],
}
_TINY_XML = (
    '<testsuites><testsuite tests="1" errors="0" failures="0">'
    '<testcase classname="x" name="t0"/></testsuite></testsuites>'
)


def _to_junit(nodeid: str) -> tuple[str, str]:
    head, sep, param = nodeid.partition("[")
    fp, *classes, fn = head.split("::")
    cn = ".".join([fp.removesuffix(".py").replace("/", "."), *classes])
    return cn, f"{fn}{sep}{param}"


def _write(tmp: Path, *, include_cap_pit: bool = True) -> None:
    sel = [
        "a/test_pure.py::test_one",
        "a/test_pit.py::test_pit_edge",
        f"{_CONF}::test_conforms[/healthz]",
        "a/test_serial.py::test_slow_lane",
    ]
    if include_cap_pit:
        sel.insert(2, "a/test_pit_capacity.py::test_capacity_pit")
    ser_id = "a/test_serial.py::test_slow_lane"
    fast, ser = [n for n in sel if n != ser_id], [ser_id]
    (tmp / "nodes-0-False.txt").write_text("\n".join(fast) + "\n", "utf-8")
    (tmp / "nodes-0-True.txt").write_text("\n".join(ser) + "\n", "utf-8")
    for fn, nodes in (("junit-0-False.xml", fast), ("junit-0-True.xml", ser)):
        root = ET.Element("testsuites")
        attrs = {
            "tests": str(len(nodes)),
            "errors": "0",
            "failures": "0",
            "skipped": "0",
        }
        st = ET.SubElement(root, "testsuite", attrs)
        for n in nodes:
            cn, nm = _to_junit(n)
            ET.SubElement(st, "testcase", {"classname": cn, "name": nm})
        (tmp / fn).write_text(ET.tostring(root, encoding="unicode"), "utf-8")


def _globs(tmp: Path) -> dict[str, str]:
    return {
        "nodes_glob": str(tmp / "nodes-*.txt"),
        "junit_glob": str(tmp / "junit-*.xml"),
    }


def test_required_from_dump_selectors_and_load_marker_dump(tmp_path: Path) -> None:
    assert required_from_dump(_DUMP, pit_marker=True, path=None) == [
        "a/test_pit.py::test_pit_edge",
        "a/test_pit_capacity.py::test_capacity_pit",
    ]
    assert required_from_dump(_DUMP, pit_marker=False, path=_CONF) == [
        f"{_CONF}::test_conforms[/healthz]"
    ]
    for dump, pit, path, pat in (
        ({f"{_CONF}::test_ok": ["unit"]}, True, _CONF, "pit selector matched no"),
        ({"a.py::t": ["pit"]}, True, _CONF, "path selector matched no"),
        ({"a.py::t": ["pit"]}, False, None, "no selector"),
    ):
        with pytest.raises(EvidenceError, match=pat):
            required_from_dump(dump, pit_marker=pit, path=path)

    valid = tmp_path / "m.json"
    valid.write_text('{"a/t.py::t": ["pit"]}', "utf-8")
    assert load_marker_dump(valid) == {"a/t.py::t": ["pit"]}
    for name, body, pat in (
        ("b.json", "{bad", "unreadable"),
        ("l.json", "[1]", "mapping"),
    ):
        (tmp_path / name).write_text(body, "utf-8")
        with pytest.raises(EvidenceError, match=pat):
            load_marker_dump(tmp_path / name)
    with pytest.raises(EvidenceError, match="unreadable"):
        load_marker_dump(tmp_path / "absent.json")


def _mut(
    xp: Path,
    attr: str | None = None,
    skip_case: str | None = None,
    extra_id: str | None = None,
) -> None:
    root = ET.parse(xp).getroot()  # noqa: S314 - local test fixture
    st = root.find("testsuite")
    assert st is not None
    if attr:
        st.set(attr, "1")
    if skip_case:
        st.set("skipped", "1")
        tc = next(c for c in st.findall("testcase") if c.get("name") == skip_case)
        ET.SubElement(tc, "skipped", {"message": "skip"})
    if extra_id:
        st.set("tests", str(int(st.get("tests", "0")) + 1))
        cn, nm = _to_junit(extra_id)
        ET.SubElement(st, "testcase", {"classname": cn, "name": nm})
    xp.write_text(ET.tostring(root, encoding="unicode"), "utf-8")


def test_run_checks_mutations_skips_and_multi_path_cli(tmp_path: Path) -> None:
    req, xp = (
        required_from_dump(_DUMP, pit_marker=True, path=None),
        tmp_path / "junit-0-False.xml",
    )
    _write(tmp_path)
    assert run_checks(req, **_globs(tmp_path)) == {
        "required": 2,
        "selection": "exactly-once",
        "junit": "lanes-consistent",
    }

    _write(tmp_path, include_cap_pit=False)
    with pytest.raises(EvidenceError, match="missing from shard selection"):
        run_checks(req, **_globs(tmp_path))

    _write(tmp_path)
    (tmp_path / "nodes-1-False.txt").write_text(
        "a/test_pit.py::test_pit_edge\n", "utf-8"
    )
    (tmp_path / "junit-1-False.xml").write_text(_TINY_XML, "utf-8")
    with pytest.raises(EvidenceError, match="duplicated across shard selection"):
        run_checks(req, **_globs(tmp_path))
    for p in ("nodes-1-False.txt", "junit-1-False.xml"):
        (tmp_path / p).unlink()

    xp.write_text(_TINY_XML, "utf-8")
    with pytest.raises(EvidenceError, match="junit invalid"):
        run_checks(req, **_globs(tmp_path))

    for cn, fail in (("test_pit_edge", True), ("test_one", False)):
        _write(tmp_path)
        _mut(xp, skip_case=cn)
        if fail:
            with pytest.raises(EvidenceError, match="skipped"):
                run_checks(req, **_globs(tmp_path))
        else:
            assert run_checks(req, **_globs(tmp_path))["required"] == 2
    for attr, pat in (("failures", "junit invalid"), ("skipped", "skipped")):
        _write(tmp_path)
        _mut(xp, attr=attr)
        with pytest.raises(EvidenceError, match=pat):
            run_checks(req, **_globs(tmp_path))

    with pytest.raises(SystemExit):
        main(["--nodes-glob", "x", "--junit-glob", "y"])
    compat = "apps/backend/tests/contract/test_validation_error_compatibility.py"
    cnid, markers = f"{compat}::test_err", tmp_path / "markers.json"
    markers.write_text(json.dumps({**_DUMP, cnid: ["integration"]}), "utf-8")
    _write(tmp_path)
    np = tmp_path / "nodes-0-False.txt"
    np.write_text(np.read_text("utf-8") + f"{cnid}\n", "utf-8")
    _mut(xp, extra_id=cnid)
    ng, jg = str(tmp_path / "nodes-*.txt"), str(tmp_path / "junit-*.xml")
    argv = ["--nodes-glob", ng, "--junit-glob", jg, "--markers", str(markers)]
    assert main([*argv, "--pit-marker", "--path", _CONF, "--path", compat]) == 0


def test_verify_junit_report_rejects_empty_malformed_skipped_and_duplicate(
    tmp_path: Path,
) -> None:
    def _write_xml(name: str, body: str) -> Path:
        p = tmp_path / name
        p.write_text(body, "utf-8")
        return p

    with pytest.raises(EvidenceError, match="unreadable"):
        verify_junit_report(tmp_path / "absent.xml")

    bad_xml = _write_xml("bad.xml", "<testsuites><testsuite")
    with pytest.raises(EvidenceError, match="malformed"):
        verify_junit_report(bad_xml)

    no_suite = _write_xml("nosuite.xml", "<testsuites/>")
    with pytest.raises(EvidenceError, match="no <testsuite>"):
        verify_junit_report(no_suite)

    empty = _write_xml(
        "empty.xml",
        '<testsuites><testsuite tests="0" errors="0" failures="0" '
        'skipped="0"/></testsuites>',
    )
    with pytest.raises(EvidenceError, match="empty"):
        verify_junit_report(empty)

    count_mismatch = _write_xml(
        "mismatch.xml",
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="0">'
        '<testcase classname="a.t" name="test_1"/></testsuite></testsuites>',
    )
    with pytest.raises(EvidenceError, match="header tests"):
        verify_junit_report(count_mismatch)

    hidden_fail = _write_xml(
        "hidden_fail.xml",
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="a.t" name="test_1"><failure message="boom"/></testcase>'
        "</testsuite></testsuites>",
    )
    with pytest.raises(EvidenceError, match="failed/errored"):
        verify_junit_report(hidden_fail)

    all_skipped = _write_xml(
        "all_skipped.xml",
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="1">'
        '<testcase classname="a.t" name="test_1"><skipped message="s"/></testcase>'
        "</testsuite></testsuites>",
    )
    with pytest.raises(EvidenceError, match=r"passed == 0|skipped"):
        verify_junit_report(all_skipped, allow_skips=True)

    mixed_skip = _write_xml(
        "mixed_skip.xml",
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="1">'
        '<testcase classname="pkg.tests.test_ok" name="test_ok"/>'
        '<testcase classname="pkg.tests.test_pit" name="test_pit_case">'
        '<skipped message="s"/></testcase>'
        "</testsuite></testsuites>",
    )
    report = verify_junit_report(mixed_skip, allow_skips=True)
    assert (report.tests, report.passed, report.skipped) == (2, 1, 1)
    with pytest.raises(EvidenceError, match="skipped"):
        verify_junit_report(mixed_skip, allow_skips=False)
    with pytest.raises(EvidenceError, match=r"mandatory.*skipped|skipped"):
        verify_junit_report(
            mixed_skip,
            allow_skips=True,
            disallow_skipped_class_prefixes=("pkg.tests.test_pit",),
        )

    dup_xml = _write_xml(
        "dup.xml",
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="0">'
        '<testcase classname="a.t" name="test_1"/>'
        '<testcase classname="a.t" name="test_1"/>'
        "</testsuite></testsuites>",
    )
    with pytest.raises(EvidenceError, match="duplicate"):
        verify_junit_report(dup_xml, disallow_duplicate_cases=True)


def test_run_junit_file_checks_and_cli_standalone_mode(tmp_path: Path) -> None:
    req = [f"{_CONF}::test_conforms[/healthz]", f"{_CONF}::test_conforms[/readyz]"]
    markers = tmp_path / "markers.json"
    markers.write_text(
        json.dumps({n: ["integration"] for n in req}),
        "utf-8",
    )

    def _emit_file(name: str, cases: list[tuple[str, str, str]]) -> Path:
        root = ET.Element("testsuites")
        sk = sum(1 for _, _, st in cases if st == "skipped")
        fl = sum(1 for _, _, st in cases if st == "failure")
        st_el = ET.SubElement(
            root,
            "testsuite",
            {
                "tests": str(len(cases)),
                "errors": "0",
                "failures": str(fl),
                "skipped": str(sk),
            },
        )
        for cn, nm, status in cases:
            tc = ET.SubElement(st_el, "testcase", {"classname": cn, "name": nm})
            if status != "passed":
                ET.SubElement(tc, status, {"message": status})
        out = tmp_path / name
        out.write_text(ET.tostring(root, encoding="unicode"), "utf-8")
        return out

    cn0, nm0 = _to_junit(req[0])
    cn1, nm1 = _to_junit(req[1])
    ok_file = _emit_file("ok.xml", [(cn0, nm0, "passed"), (cn1, nm1, "passed")])
    res = run_junit_file_checks(req, junit_file=ok_file)
    assert res == {
        "required": 2,
        "selection": "standalone-junit",
        "junit": "passed-zero-skips",
    }
    assert (
        main(
            [
                "--junit-file",
                str(ok_file),
                "--markers",
                str(markers),
                "--path",
                _CONF,
            ]
        )
        == 0
    )

    # Duplicate required test masking a missing required test must fail closed.
    dup_mask = _emit_file("dup_mask.xml", [(cn0, nm0, "passed"), (cn0, nm0, "passed")])
    with pytest.raises(EvidenceError, match=r"missing|duplicated"):
        run_junit_file_checks(req, junit_file=dup_mask)

    # Extra duplicate of a required test (even when both present) must fail closed.
    dup_extra = _emit_file(
        "dup_extra.xml",
        [(cn0, nm0, "passed"), (cn0, nm0, "passed"), (cn1, nm1, "passed")],
    )
    with pytest.raises(EvidenceError, match="duplicated"):
        run_junit_file_checks(req, junit_file=dup_extra)

    # Skipped test in standalone contract-conformance must fail closed.
    skipped_file = _emit_file(
        "skipped.xml", [(cn0, nm0, "passed"), (cn1, nm1, "skipped")]
    )
    with pytest.raises(EvidenceError, match="skipped"):
        run_junit_file_checks(req, junit_file=skipped_file)


def test_missing_required_files_and_class_prefixes(tmp_path: Path) -> None:
    xml_path = tmp_path / "partial.xml"
    xml_path.write_text(
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="pkg.tests.test_a.TestCase" name="test_one"/>'
        "</testsuite></testsuites>",
        "utf-8",
    )
    report = verify_junit_report(xml_path)
    assert report.passed == 1
    assert missing_class_prefixes((report,), ("pkg.tests.test_a",)) == []
    assert missing_class_prefixes(
        (report,), ("pkg.tests.test_a", "pkg.tests.test_b")
    ) == ["pkg.tests.test_b"]
    assert missing_required_files(
        (report,), ("pkg/tests/test_a.py", "pkg/tests/test_b.py")
    ) == ["pkg/tests/test_b.py"]


def test_exact_nodeid_diff_dedup_preserves_e2e_serial_slow_and_rejects_skips(
    tmp_path: Path,
) -> None:
    """E5: Required \\ VerifiedPassed keeps PIT+E2E, serial PIT, and slow contract."""
    pit_fast = [f"packages/data/tests/test_p.py::test_fast_{i}" for i in range(4)]
    pit_serial = [f"packages/data/tests/test_ps.py::test_serial_{i}" for i in range(2)]
    pit_e2e = [f"packages/data/tests/test_pe.py::test_e2e_{i}" for i in range(3)]
    all_pit = [*pit_fast, *pit_serial, *pit_e2e]

    def _mk_xml(name: str, cases: list[tuple[str, str]]) -> Path:
        root = ET.Element("testsuites")
        sk = sum(1 for _, st in cases if st == "skipped")
        ts = ET.SubElement(
            root,
            "testsuite",
            {
                "tests": str(len(cases)),
                "errors": "0",
                "failures": "0",
                "skipped": str(sk),
            },
        )
        for nid, st in cases:
            cn, nm = _to_junit(nid)
            tc = ET.SubElement(ts, "testcase", {"classname": cn, "name": nm})
            if st != "passed":
                ET.SubElement(tc, st, {"message": st})
        p = tmp_path / name
        p.write_text(ET.tostring(root, encoding="unicode"), encoding="utf-8")
        return p

    fast_rep = verify_junit_report(
        _mk_xml("fast.xml", [(n, "passed") for n in pit_fast])
    )
    assert verified_passed_nodeids(fast_rep, all_pit) == set(pit_fast)
    rem = compute_remaining_required_nodes(all_pit, [fast_rep])
    assert rem == [*pit_serial, *pit_e2e]

    rem_rep = verify_junit_report(
        _mk_xml("rem.xml", [(n, "passed") for n in rem]), allow_skips=False
    )
    res = verify_combined_required_suite_evidence(all_pit, [fast_rep, rem_rep])
    assert res["required"] == len(all_pit)

    # Skipped required node in fast_rep is NOT subtracted and fails combined proof.
    skip_fast = verify_junit_report(
        _mk_xml(
            "skip_fast.xml",
            [(pit_fast[0], "skipped"), *((n, "passed") for n in pit_fast[1:])],
        ),
        allow_skips=True,
    )
    assert pit_fast[0] in compute_remaining_required_nodes(all_pit, [skip_fast])
    with pytest.raises(EvidenceError, match="skipped"):
        verify_combined_required_suite_evidence(all_pit, [skip_fast, rem_rep])


def test_generic_marker_selector_snapshot_capacity_and_cli_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tooling.quality.required_suite_evidence as rse

    dump = {
        **_DUMP,
        "packages/backtest/tests/integration/test_golden_baseline.py::test_snap": [
            "integration",
            "snapshot",
        ],
    }
    assert required_from_dump(dump, markers=("snapshot",)) == [
        "packages/backtest/tests/integration/test_golden_baseline.py::test_snap"
    ]
    assert required_from_dump(dump, markers=("capacity",)) == [
        "a/test_pit_capacity.py::test_capacity_pit"
    ]
    assert required_from_dump(dump, pit_marker=True, markers=("snapshot",)) == [
        "a/test_pit.py::test_pit_edge",
        "a/test_pit_capacity.py::test_capacity_pit",
        "packages/backtest/tests/integration/test_golden_baseline.py::test_snap",
    ]
    with pytest.raises(EvidenceError, match="snapshot selector matched no"):
        required_from_dump(_DUMP, markers=("snapshot",))
    with pytest.raises(EvidenceError, match="non-empty"):
        required_from_dump(dump, markers=("",))

    # Corrupt marker dump with empty marker name fails closed.
    bad_markers = tmp_path / "bad_markers.json"
    bad_markers.write_text('{"a/t.py::t": [""]}', encoding="utf-8")
    with pytest.raises(EvidenceError, match="mapping"):
        load_marker_dump(bad_markers)

    markers_file = tmp_path / "markers.json"
    markers_file.write_text(json.dumps(dump), encoding="utf-8")
    snap_xml = tmp_path / "junit-snapshot.xml"
    cn, nm = _to_junit(
        "packages/backtest/tests/integration/test_golden_baseline.py::test_snap"
    )
    snap_xml.write_text(
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        f'<testcase classname="{cn}" name="{nm}"/></testsuite></testsuites>',
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--junit-file",
                str(snap_xml),
                "--markers",
                str(markers_file),
                "--marker",
                "snapshot",
            ]
        )
        == 0
    )
    with pytest.raises(EvidenceError, match="missing from junit"):
        main(
            [
                "--junit-file",
                str(snap_xml),
                "--markers",
                str(markers_file),
                "--marker",
                "capacity",
            ]
        )

    # CLI guards: --dump-to rejects selectors, blank --marker / --path rejected.
    for bad_argv in (
        ["--dump-to", str(tmp_path / "m.json"), "--marker", "snapshot"],
        ["--dump-to", str(tmp_path / "m.json"), "--pit-marker"],
        ["--dump-to", str(tmp_path / "m.json"), "--path", _CONF],
        ["--junit-file", str(snap_xml), "--marker", ""],
        ["--junit-file", str(snap_xml), "--path", "  "],
    ):
        with pytest.raises(SystemExit):
            main(bad_argv)

    # Live collection path used by deep-ci backend-capacity (no --markers file).
    seen_targets: list[tuple[str, ...]] = []

    def _fake_collect(
        _dp: Path, *, target_paths: tuple[str, ...] = ()
    ) -> dict[str, list[str]]:
        seen_targets.append(tuple(target_paths))
        return dump

    monkeypatch.setattr(rse, "collect_marker_dump", _fake_collect)
    cap_xml = tmp_path / "junit-cap.xml"
    cap_cn, cap_nm = _to_junit("a/test_pit_capacity.py::test_capacity_pit")
    cap_xml.write_text(
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        f'<testcase classname="{cap_cn}" name="{cap_nm}"/></testsuite></testsuites>',
        encoding="utf-8",
    )
    assert main(["--junit-file", str(cap_xml), "--marker", "capacity"]) == 0
    assert seen_targets == [()]

    # --contract-conformance enforces all 3 CONTRACT_CONFORMANCE_FILES.
    from tooling.quality.test_selection import CONTRACT_CONFORMANCE_FILES

    c0, c1, c2 = CONTRACT_CONFORMANCE_FILES
    con_dump = tmp_path / "con-markers.json"
    con_dump.write_text(
        json.dumps(
            {
                f"{c0}::test_c0": ["integration"],
                f"{c1}::test_c1": ["integration"],
                f"{c2}::test_c2": ["integration"],
            }
        ),
        encoding="utf-8",
    )
    con_xml_full = tmp_path / "con-full.xml"
    con_cases = "".join(
        f'<testcase classname="{_to_junit(n)[0]}" name="{_to_junit(n)[1]}"/>'
        for n in (f"{c0}::test_c0", f"{c1}::test_c1", f"{c2}::test_c2")
    )
    con_xml_full.write_text(
        f'<testsuites><testsuite tests="3" errors="0" failures="0" skipped="0">'
        f"{con_cases}</testsuite></testsuites>",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--junit-file",
                str(con_xml_full),
                "--markers",
                str(con_dump),
                "--contract-conformance",
            ]
        )
        == 0
    )

    # Dropping the 3rd contract file fails closed!
    con_xml_partial = tmp_path / "con-partial.xml"
    partial_cases = "".join(
        f'<testcase classname="{_to_junit(n)[0]}" name="{_to_junit(n)[1]}"/>'
        for n in (f"{c0}::test_c0", f"{c1}::test_c1")
    )
    con_xml_partial.write_text(
        f'<testsuites><testsuite tests="2" errors="0" failures="0" skipped="0">'
        f"{partial_cases}</testsuite></testsuites>",
        encoding="utf-8",
    )
    with pytest.raises(EvidenceError, match="test_openapi_naming_and_aip140_standards"):
        main(
            [
                "--junit-file",
                str(con_xml_partial),
                "--markers",
                str(con_dump),
                "--contract-conformance",
            ]
        )


def test_verify_empty_junit_report_and_scoped_collect_marker_dump(
    tmp_path: Path,
) -> None:
    empty_ok = tmp_path / "empty-ok.xml"
    empty_ok.write_text(
        '<testsuites><testsuite tests="0" errors="0" failures="0" skipped="0"/>'
        "</testsuites>",
        encoding="utf-8",
    )
    rse.verify_empty_junit_report(empty_ok, label="upfront")

    with pytest.raises(EvidenceError, match="unreadable"):
        rse.verify_empty_junit_report(tmp_path / "missing.xml", label="upfront")

    for name, xml_body, match in (
        ("bad.xml", "<broken", "malformed"),
        ("nosuite.xml", "<root/>", "no <testsuite>"),
        (
            "nonempty.xml",
            '<testsuite tests="1" errors="0" failures="0" skipped="0">'
            '<testcase classname="a" name="b"/></testsuite>',
            "expected empty junit report",
        ),
        (
            "err.xml",
            '<testsuite tests="0" errors="1" failures="0" skipped="0"/>',
            "expected empty junit report",
        ),
        (
            "skip.xml",
            '<testsuite tests="0" errors="0" failures="0" skipped="1"/>',
            "expected empty junit report",
        ),
    ):
        p = tmp_path / name
        p.write_text(xml_body, encoding="utf-8")
        with pytest.raises(EvidenceError, match=match):
            rse.verify_empty_junit_report(p, label="upfront")

    # Isolated root != _REPO_ROOT collects markers from target root, and scoped
    # empty test file (pytest exit code 5) returns {} cleanly while unfiltered
    # exit code 5 fails closed.
    iso_root = tmp_path / "iso_repo"
    (iso_root / "apps/backend/tests/integration").mkdir(parents=True)
    (iso_root / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\nmarkers = ["serial", "pit"]\n',
        encoding="utf-8",
    )
    t_real = iso_root / "apps/backend/tests/integration/test_iso.py"
    t_real.write_text(
        "import pytest\n@pytest.mark.serial\ndef test_iso_one(): assert True\n",
        encoding="utf-8",
    )
    t_empty = iso_root / "apps/backend/tests/integration/test_empty.py"
    t_empty.write_text("# empty file with zero test functions\n", encoding="utf-8")

    dump_real = rse.collect_marker_dump(
        tmp_path / "dump-real.json",
        target_paths=("apps/backend/tests/integration/test_iso.py",),
        root=iso_root,
    )
    assert dump_real == {
        "apps/backend/tests/integration/test_iso.py::test_iso_one": ["serial"]
    }

    dump_empty = rse.collect_marker_dump(
        tmp_path / "dump-empty.json",
        target_paths=("apps/backend/tests/integration/test_empty.py",),
        root=iso_root,
    )
    assert dump_empty == {}

    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    (empty_repo / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\n", encoding="utf-8"
    )
    with pytest.raises(EvidenceError, match="unfiltered marker collection failed"):
        rse.collect_marker_dump(tmp_path / "dump-unfiltered.json", root=empty_repo)
