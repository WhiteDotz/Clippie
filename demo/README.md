# Demo — the whole thing, with nothing attached

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python demo/run_demo.py     # → http://127.0.0.1:8123
```

No WhatsApp account. No Telegram bot. No printer. One page, two panes: the
left one is the customer's phone, the right one is the owner's Telegram —
inline buttons included. Print jobs land in `demo/printed/` as files.

Try it:

1. Customer types `menu`, then `1`.
2. Customer attaches a PDF and says `blanco y negro`, then `listo`.
3. Clippy rasterizes the file, measures ink coverage, prices it from
   `prices.yaml`, and shows the customer a breakdown to confirm.
4. Customer says `sí` → the order shows up on the owner's side with buttons.
5. Owner clicks **Aceptar** → the customer is notified on WhatsApp and the job
   is printed. Look in `demo/printed/`: the PDF is there, and the `.opts` file
   next to it holds the CUPS options it would have been sent with
   (`ColorModel=Gray` for a black-and-white order).
6. Owner types `p001 listo`, then `p001 pagado 20` — the customer gets both
   messages, the debt is settled in the DB.

## What is fake, precisely

| Real thing | In the demo |
|---|---|
| Baileys bridge (WhatsApp) | the left pane; media is staged into `demo/files/` exactly where the bridge would put it |
| Telegram admin bot | the right pane; `FakeBot`/`FakeQuery` implement the two methods the library actually calls |
| CUPS printer | `demo/lp`, first on `PATH`, copies the job into `demo/printed/` |

Everything between those three edges is the product, unmodified: the same
aiohttp webhook, the same conversation state machine and phone lock, the same
SQLite store, the same ink estimator (Ghostscript really rasterizes your PDF),
the same `tools_print` (LibreOffice really converts a `.docx` before printing).
**No demo-only branches were added to the library.** The demo composes it from
the outside, which is also the honest test of whether those seams exist at all.

## Notes

- Ports are `8123` (page) and `5055` (webhook), deliberately *not* the
  production defaults, so this runs on a box where the real service is already
  listening. Override with `DEMO_PORT` / `WA_WEBHOOK_PORT`.
- State lives in `demo/demo.db`. Delete it to start from zero.
- The ink estimator degrades gracefully: without Ghostscript or LibreOffice
  installed it simply suggests no price, and the owner sets one by typing
  `p001 aprobar 45`. The flow does not break.
- The AI description path (menu option `2`) shells out to a local CLI agent. If
  none is installed it falls back to a keyword heuristic — also without
  breaking. That fallback is the point, so it is worth seeing.
