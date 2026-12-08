"""Plain-assert tests for the CLI output parsers (run: python tests/test_parsers.py)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from makito_ssh import parse_ping, parse_streams, stream_summary  # noqa: E402

HERE = os.path.dirname(__file__)


def test_streams_decoder():
    text = open(os.path.join(HERE, "fixtures", "stream_all_get_all_decoder.txt")).read()
    s = parse_streams(text)
    assert [x["id"] for x in s] == ["1", "2", "3", "4"]
    assert s[0]["name"] == "CDN feed A" and s[0]["health"] == "stopped"
    assert s[0]["encapsulation"] == "TS-SRT" and s[0]["latency"] == "125 ms"
    four = s[3]
    assert four["state"] == "CONNECTING" and four["health"] == "connecting"
    assert four["output"] == "DECODER-1" and four["bitrate_kbps"] == 0
    assert four["srt_lost"] == 4 and four["reconnections"] == 3
    assert abs(four["rtt_ms"] - 43.774) < 1e-6
    assert four["last_error"].startswith("110")
    assert stream_summary(s) == ("1 connecting", "warn")
    assert stream_summary(s[:3]) == ("stopped", "idle")
    live = dict(four, health="live", bitrate_kbps=7900.0)
    assert stream_summary([live]) == ("1 live · 7.9 Mb/s", "ok")


def test_ping():
    assert parse_ping("Reply from 1.2.3.4: bytes=32 time=3ms TTL=61\n(0% loss)", 1)["hops"] == 3


if __name__ == "__main__":
    test_streams_decoder()
    test_ping()
    print("all parser tests passed")


def test_encoder_streams():
    from makito_ssh import parse_streams, stream_summary
    s = parse_streams(open(os.path.join(HERE, "fixtures", "stream_all_get_all_encoder.txt")).read())
    assert [x["id"] for x in s] == ["1", "2", "3"]
    # STOPPED with a stale bitrate must still be stopped, never live
    assert all(x["health"] == "stopped" for x in s), [x["health"] for x in s]
    assert s[1]["rtt_ms"] == 43.668 and s[1]["srt_dropped"] == 996 and s[1]["srt_resent"] == 7229
    assert s[1]["aes"] == "On" and s[1]["latency"] == "2000 ms"
    assert s[2]["rtt_ms"] == 0 and s[2]["reconnections"] == 0   # "SRT v:" never-connected block
    assert stream_summary(s) == ("stopped", "idle")


def test_videnc():
    from makito_ssh import parse_encoders
    e = parse_encoders(open(os.path.join(HERE, "fixtures", "videnc_get_all_encoder.txt")).read())
    assert len(e) == 2
    assert e[0]["health"] == "ok" and e[0]["input_format"] == "1280x720p59"
    assert e[0]["bitrate_kbps"] == 3563 and e[0]["load"] == 34 and e[0]["fps"] == 59.95
    assert e[1]["health"] == "no_input" and e[1]["dropped"] == 12
    assert parse_encoders("-sh: videnc: command not found") == []


if __name__ == "__main__":
    test_encoder_streams()
    test_videnc()
    print("encoder parser tests passed")
