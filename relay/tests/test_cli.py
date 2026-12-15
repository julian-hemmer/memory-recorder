import pytest

from relay.cli import build_parser


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("relay ")


def test_scan_defaults() -> None:
    args = build_parser().parse_args(["scan"])
    assert args.timeout == 5.0


def test_dump_arguments() -> None:
    args = build_parser().parse_args(["dump", "F4:12:FA:01:02:03", "out", "--count", "3"])
    assert (args.address, str(args.dir), args.count) == ("F4:12:FA:01:02:03", "out", 3)
