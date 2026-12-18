# RoomPilot demo film

The [English walkthrough](../../docs/RoomPilot-demo.mp4) runs for 2 minutes 50 seconds. It visualizes a recorded local run using animated diagrams and captions. The published edition also presents translated excerpts from a separate ASI:One booking conversation and credits two SUBLET purchases and a weather trial. The Kingmaker Scout scores and reply times come from a public board snapshot taken at 22:34 UTC on December 18, 2026. The venue, calendar, settlement and faults are simulated. The soundtrack comes from the synthesizer in [score.py](score.py).

## Reproduce the film

Use macOS with Python 3.12, the built-in Avenir Next, Menlo and Apple SD Gothic Neo fonts, and the [project environment](../../README.md). From the project root, install the optional renderer packages in the ignored scratch directory.

```sh
.venv/bin/python -m pip install --target data/video/deps Pillow==13.0.0 numpy==2.3.5 resvg-py==0.5.0 imageio-ffmpeg==0.8.2
.venv/bin/python -B scripts/render_demo.py --preview
.venv/bin/python -B scripts/render_demo.py --reuse-run
```

The first invocation runs [record.py](record.py) against a temporary database with throwaway identities. It checks confirmation, duplicate approvals, lost replies, a changed price and a mismatched receipt. The new confirmation numbers and the next Friday date will differ between runs. Inspect `data/video/panels.jpg` before encoding. The second invocation reuses that run, renders 15 scenes and replaces `output/RoomPilot-demo.mp4`. The 1600 × 900 file uses 24 frames per second, H.264 video and stereo AAC audio.

## Review before sharing

By default, the evidence scenes show the local chat transcript and the 18-step execution log. The renderer can include separately verified public material when supplied.

- `data/demo_evidence.json` may contain an `asi` array with `question` and `answer` strings. Up to two exchanges appear as transcript excerpts. A reviewed `data/video/asi.png` capture takes precedence over the transcript.
- The same JSON file may contain a `partners` array with `name`, `creator` and `reply` strings. Up to three credited responses appear. These records alone do not prove marketplace purchases.
- The published edition adds independently checked SUBLET library records under `library` with a separate public board snapshot under `scoreboard`. A trial reply alone never counts as a purchase.
- Only add content that may be published. Remove private account details, approvals, keys and personal data first. Verify each claim and visually inspect the resulting frames before sharing. Keep the entire `data/` directory private.

After changes to these inputs, rerun the preview with `--reuse-run`. Rebuild the evidence scenes and closing card with `.venv/bin/python -B scripts/render_demo.py --reuse-run --scenes 11 12 13 14` if the other scene files from the same render are still available.
