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


def test_viddec():
    # Field names are a best guess (no real decoder output yet) - see the fixture name.
    from makito_ssh import parse_decoders
    d = parse_decoders(open(os.path.join(HERE, "fixtures", "viddec_get_all_decoder_GUESSED.txt")).read())
    assert [x["health"] for x in d] == ["ok", "no_input"], d
    assert d[0]["input"] == "4" and d[0]["bitrate_kbps"] == 7812 and d[0]["fps"] == 59.94
    assert d[0]["resolution"] == "1920x1080i" and d[1]["dropped"] == 14
    assert parse_decoders("-sh: viddec: command not found") == []


def test_config_only():
    from makito_ssh import config_only
    text = open(os.path.join(HERE, "fixtures", "stream_all_get_all_encoder.txt")).read()
    c = config_only(text)
    assert "UDP Port" in c and "Added Latency" in c and "Audio (\"Audio Encoder 0\":0)" in c
    assert "Statistics" not in c and "Resent Packets" not in c and "Source Port" not in c
    assert c.count("Stream ID") == 3


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("all parser tests passed")

