"""Print the website's Model details page to deploy/site/<PDF_NAME>.

Run after changing the model page or retraining:  python scripts/make_model_pdf.py
Starts the site locally, prints /model-print with Edge, Chrome or Playwright's Chromium, stops it.
The footer carries page numbers only, no dates.
"""

import socket
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

SITE = Path(__file__).resolve().parent.parent / "deploy" / "site"
sys.path.insert(0, str(SITE))
from model_page import PDF_NAME  # noqa: E402

FOOTER = ('<div style="font:9px sans-serif;width:100%;text-align:center;color:#666">'
          'Rice Plant Health Scanner | Model details | page '
          '<span class="pageNumber"></span> of <span class="totalPages"></span></div>')


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def strip_dates(path: Path) -> None:
    """Rewrite the PDF with a plain title and author only: no creation/modification dates."""
    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(path)
    n = len(reader.pages)
    writer = PdfWriter()              # fresh document info: Chromium's dates are not copied
    for p in reader.pages:
        writer.add_page(p)
    writer.add_metadata({"/Title": "Rice Plant Health Scanner - Model details",
                         "/Author": "eMathrix Technologies"})
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        writer.write(f)
    assert len(PdfReader(tmp).pages) == n, "page lost while removing dates"
    tmp.replace(path)


def main() -> None:
    port = free_port()
    server = subprocess.Popen([sys.executable, "app.py"], cwd=SITE,
                              env={**__import__("os").environ, "PORT": str(port)},
                              stdout=subprocess.DEVNULL)
    try:
        time.sleep(1.5)
        out = SITE / PDF_NAME
        with sync_playwright() as p:
            browser = None
            for channel in ("msedge", "chrome", None):      # whichever is installed
                try:
                    browser = p.chromium.launch(channel=channel) if channel else p.chromium.launch()
                    break
                except Exception:  # noqa: BLE001 - try the next browser
                    continue
            if browser is None:
                raise SystemExit("no browser for printing: install Edge or Chrome, "
                                 "or run: playwright install chromium")
            page = browser.new_page(color_scheme="light")
            page.goto(f"http://127.0.0.1:{port}/model-print", wait_until="networkidle")
            page.pdf(path=str(out), format="A4", print_background=True,
                     margin={"top": "16mm", "bottom": "18mm", "left": "14mm", "right": "14mm"},
                     display_header_footer=True, header_template="<span></span>",
                     footer_template=FOOTER)
            browser.close()
        strip_dates(out)
        print("wrote", out)
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
