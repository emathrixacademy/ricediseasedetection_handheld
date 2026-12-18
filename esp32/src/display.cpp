#include "display.h"
#include "config.h"
#include <JPEGDEC.h>

// Palette. Dark background so the panel is readable in the field without the
// backlight at full brightness, and so a white screen means "broken" rather
// than "idle" -- the failure that cost a day was invisible precisely because
// white is what an unwritten ILI9341 shows.
static const uint16_t C_BG      = ILI9341_BLACK;
static const uint16_t C_BAR     = 0x018C;   // dark slate header
static const uint16_t C_RULE    = 0x2124;   // hairline under the header
static const uint16_t C_TEXT    = ILI9341_WHITE;
static const uint16_t C_LABEL   = 0xC618;   // light grey: 0x8410 was unreadable at arm's length
static const uint16_t C_OK      = 0x07E0;   // green
static const uint16_t C_WARN    = 0xFD20;   // amber
static const uint16_t C_FAULT   = 0xF800;   // red

// ----- layout -------------------------------------------------------------
//
// The first version packed four label/value rows into the top 160 px of a
// 320 px portrait screen and left the bottom half empty, which reads as a
// device that has crashed halfway through drawing. This one is built the
// other way round: three cards share whatever height is left between the
// header and the footer, so the screen is full at 240 x 320 and still fits
// 320 x 240 if the panel is ever mounted on its side.
//
// Each card is a label in small grey type with the value in large type under
// it, and an optional detail line under that. A value you can read at arm's
// length matters more here than fitting more of them on: this is the only
// thing the handheld can tell its operator.

static const int16_t MARGIN    = 12;
static const int16_t HEADER_H  = 38;
static const int16_t FOOTER_H  = 18;     // fits the size-2 button labels
static const int16_t CARDS     = 3;

struct Layout {
    int16_t cardY0, cardH, footerY;
    uint8_t titleSize, labelSize, valueSize;
    int16_t valueDy, detailDy;      // offsets from the top of a card
};

// Type is sized to the card, not fixed. A character is 6 px wide and 8 tall
// per size step, so a size-4 value is 24 x 32 px: "WAITING" comes to 168 px,
// inside the 240 a portrait screen gives, and a card needs about 76 px of
// height to carry a label, that value and a detail line underneath. Portrait
// hands each card 83 px, so it gets the large type; a shorter card steps down
// rather than overlapping its neighbour.
static Layout layoutFor(int16_t w, int16_t h) {
    Layout L;
    L.footerY = h - FOOTER_H + 4;
    const int16_t top   = HEADER_H + 10;
    const int16_t avail = (h - FOOTER_H - 6) - top;
    L.cardH   = avail / CARDS;
    L.cardY0  = top;

    int16_t gap = 6;
    if (L.cardH >= 76 && w >= 220) {
        L.labelSize = 2; L.valueSize = 4;
    } else if (L.cardH >= 54 && w >= 300) {
        // The handheld: 320 x 240 gives 56 px cards. Size-2 labels and
        // size-3 values with 3 px gaps leave room for the detail line.
        L.labelSize = 2; L.valueSize = 3; gap = 3;
    } else if (L.cardH >= 56 && w >= 220) {
        L.labelSize = 1; L.valueSize = 3;
    } else {
        L.labelSize = 1; L.valueSize = 2;
    }
    L.titleSize = (w >= 220) ? 3 : 2;

    L.valueDy  = L.labelSize * 8 + gap;
    L.detailDy = L.valueDy + L.valueSize * 8 + gap;
    return L;
}

Display::Display()
    : tft_(TFT_CS_PIN, TFT_DC_PIN, TFT_RST_PIN),
      ready_(false),
      powerMode_(0), madctl_(0), pixelFmt_(0), selfDiag_(0),
      adcOk_(false), dacOk_(false),
      battVolts_(0.0f), battValid_(false),
      piSeen_(false), piLastMs_(0),
      rotation_(TFT_ROTATION),
      onStatusScreen_(false), onImage_(false), imageCaption_(""), lastTickMs_(0),
      drawnBattVolts_(-1.0f), drawnBattValid_(false), drawnPiLink_("") {}

bool Display::begin() {
    tft_.begin(TFT_SPI_HZ);
    delay(120);

    // Ask the controller who it is. These four registers are independent, so
    // four simultaneously correct values cannot be crosstalk.
    powerMode_ = tft_.readcommand8(ILI9341_RDMODE);
    madctl_    = tft_.readcommand8(ILI9341_RDMADCTL);
    pixelFmt_  = tft_.readcommand8(ILI9341_RDPIXFMT);
    selfDiag_  = tft_.readcommand8(ILI9341_RDSELFDIAG);

    const bool silent = (powerMode_ == 0x00 && pixelFmt_ == 0x00 && selfDiag_ == 0x00) ||
                        (powerMode_ == 0xFF && pixelFmt_ == 0xFF && selfDiag_ == 0xFF);

    ready_ = !silent
             && (powerMode_ & 0x80)                   // booster on
             && (pixelFmt_ == TFT_EXPECT_PIXFMT)
             && (selfDiag_ == TFT_EXPECT_SELFDIAG);

    tft_.setRotation(rotation_);
    tft_.fillScreen(C_BG);
    return ready_;
}

void Display::setRotation(uint8_t r) {
    rotation_ = r & 0x03;
    if (!ready_) return;
    tft_.setRotation(rotation_);
    // The old frame is still in memory under the new geometry, so repaint.
    // Force the self-updating cards to redraw too by clearing what we believe
    // is already on the glass.
    drawnBattVolts_ = -1.0f;
    drawnPiLink_    = "";
    showStatus();
}

String Display::diagnostic() const {
    char buf[96];
    snprintf(buf, sizeof(buf),
             "power 0x%02X madctl 0x%02X pixfmt 0x%02X selfdiag 0x%02X%s",
             powerMode_, madctl_, pixelFmt_, selfDiag_,
             ready_ ? "" : "  <- panel did not verify");
    return String(buf);
}

// ----- drawing helpers ----------------------------------------------------

void Display::drawFrame(const char* title) {
    const Layout L = layoutFor(tft_.width(), tft_.height());
    tft_.fillScreen(C_BG);
    tft_.fillRect(0, 0, tft_.width(), HEADER_H, C_BAR);
    tft_.drawFastHLine(0, HEADER_H, tft_.width(), C_RULE);
    tft_.setTextColor(C_TEXT);
    tft_.setTextSize(L.titleSize);
    tft_.setCursor(MARGIN, (HEADER_H - L.titleSize * 8) / 2);
    tft_.print(title);
}

// One card: small grey label, large value under it, optional detail under
// that. Clears its own band first so a card can be repainted on its own
// without touching the rest of the screen.
void Display::drawCard(uint8_t index, const char* label, const String& value,
                       uint16_t colour, const String& detail) {
    const Layout L = layoutFor(tft_.width(), tft_.height());
    const int16_t y = L.cardY0 + index * L.cardH;

    // Clear to within 2 px of the next card. The detail line sits low in a
    // short card, and a band that stopped 4 px earlier left its bottom two
    // rows of pixels behind on every repaint.
    tft_.fillRect(0, y, tft_.width(), L.cardH - 2, C_BG);

    tft_.setTextSize(L.labelSize);
    tft_.setTextColor(C_LABEL);
    tft_.setCursor(MARGIN, y);
    tft_.print(label);

    tft_.setTextSize(L.valueSize);
    tft_.setTextColor(colour);
    tft_.setCursor(MARGIN, y + L.valueDy);
    tft_.print(value);

    if (detail.length()) {
        tft_.setTextSize(1);
        tft_.setTextColor(C_LABEL);
        tft_.setCursor(MARGIN, y + L.detailDy);
        tft_.print(detail);
    }
}

void Display::drawKeys(int16_t y, int16_t h, uint16_t bg) {
    tft_.fillRect(0, y, tft_.width(), h, bg);
    tft_.setTextSize(2);
    const int16_t ty = y + (h - 16) / 2;
    const int16_t cw = 12;                                   // size-2 character width
    tft_.setTextColor(C_TEXT);
    tft_.setCursor(MARGIN, ty);
    tft_.print(keys_[0]);
    tft_.setTextColor(ILI9341_YELLOW);                       // the red button: the action
    tft_.setCursor((tft_.width() - (int16_t)keys_[1].length() * cw) / 2, ty);
    tft_.print(keys_[1]);
    tft_.setTextColor(C_TEXT);
    tft_.setCursor(tft_.width() - MARGIN - (int16_t)keys_[2].length() * cw, ty);
    tft_.print(keys_[2]);
}

void Display::setKeys(const String& left, const String& mid, const String& right) {
    if (keysSet_ && keys_[0] == left && keys_[1] == mid && keys_[2] == right) return;
    keys_[0] = left;
    keys_[1] = mid;
    keys_[2] = right;
    keysSet_ = true;
    if (!ready_) return;
    if (onImage_) {
        imageCaption_ = "\x01";         // the next frame repaints the strip
    } else {
        drawKeys(tft_.height() - FOOTER_H, FOOTER_H, C_BG);
    }
}

void Display::drawFooter(const String& text) {
    if (keysSet_) {
        drawKeys(tft_.height() - FOOTER_H, FOOTER_H, C_BG);
        return;
    }
    const Layout L = layoutFor(tft_.width(), tft_.height());
    tft_.fillRect(0, L.footerY - 2, tft_.width(), FOOTER_H, C_BG);
    tft_.setTextSize(1);
    tft_.setTextColor(C_LABEL);
    tft_.setCursor(MARGIN, L.footerY);
    tft_.print(text);
}

// ----- state --------------------------------------------------------------

void Display::setAfe(bool adcOk, bool dacOk) {
    adcOk_ = adcOk;
    dacOk_ = dacOk;
}

void Display::setBattery(float volts, bool valid) {
    battVolts_ = volts;
    battValid_ = valid;
}

void Display::notePiMessage() {
    piSeen_   = true;
    piLastMs_ = millis();
}

// ----- screens ------------------------------------------------------------

void Display::showBoot() {
    if (!ready_) return;
    onStatusScreen_ = false;
    onImage_ = false;
    tft_.fillScreen(C_BG);

    const int16_t mid = tft_.height() / 2;
    tft_.setTextColor(C_TEXT);
    tft_.setTextSize(4);
    tft_.setCursor(MARGIN, mid - 46);
    tft_.print("RICE");
    tft_.setCursor(MARGIN, mid - 10);
    tft_.print("BOT");

    tft_.setTextSize(1);
    tft_.setTextColor(C_LABEL);
    tft_.setCursor(MARGIN, mid + 34);
    tft_.print("EMX-2026-RICEBOT-02");
    tft_.setCursor(MARGIN, mid + 48);
    tft_.print("starting");
}

void Display::showStatus() {
    if (!ready_) return;
    drawFrame("STATUS");
    onStatusScreen_ = true;
    onImage_ = false;

    // Card 0: the analog front end. Name the half that failed -- "FAULT"
    // alone sends someone probing the whole analog board.
    const bool afe = adcOk_ && dacOk_;
    String detail;
    if (afe)                     detail = "ADS1115 0x49   MCP4725 0x60";
    else if (!adcOk_ && !dacOk_) detail = "ADS1115 and MCP4725 missing";
    else if (!adcOk_)            detail = "ADS1115 missing";
    else                         detail = "MCP4725 missing";

    drawCard(0, "FRONT END", afe ? "READY" : "FAULT",
             afe ? C_OK : C_FAULT, detail);

    drawBatteryRow();
    drawPiLinkRow();

    // The register read-back used to live here. It belongs in the boot log,
    // not on a device carried into a field: once the panel has verified, the
    // numbers say nothing an operator can act on, and if it has not verified
    // nothing is drawn at all -- so they could never be read when they
    // mattered. Serial keeps them; the glass gets the device name.
    drawFooter("EMX-2026-RICEBOT-02");
}

void Display::drawBatteryRow() {
    if (!battValid_) {
        // No reading is not 0.00 V. Saying so keeps a dead ADC, or a device
        // nobody has asked for a battery reading yet, from presenting as a
        // flat cell.
        drawCard(1, "BATTERY", "--", C_LABEL, "no reading yet");
    } else {
        char b[12];
        snprintf(b, sizeof(b), "%.2f V", battVolts_);
        // Per-cell thresholds times the number of cells (config.h).
        const bool low  = battVolts_ < BATT_CELL_LOW_V * BATT_CELLS;
        const bool mid  = battVolts_ < BATT_CELL_MID_V * BATT_CELLS;
        drawCard(1, "BATTERY", b,
                 low ? C_FAULT : (mid ? C_WARN : C_OK),
                 low ? "nearly empty" : (mid ? "getting low" : ""));
    }
    drawnBattVolts_ = battVolts_;
    drawnBattValid_ = battValid_;
}

void Display::drawPiLinkRow() {
    String value, detail;
    uint16_t colour;

    if (!piSeen_) {
        value  = "WAITING";
        detail = "no message from the Pi yet";
        colour = C_WARN;
    } else {
        const uint32_t age = millis() - piLastMs_;
        if (age > PI_LINK_STALE_MS) {
            char s[24];
            snprintf(s, sizeof(s), "quiet for %lus",
                     (unsigned long)(age / 1000));
            value  = "QUIET";
            detail = s;
            colour = C_WARN;
        } else {
            value  = "UP";
            detail = "";
            colour = C_OK;
        }
    }

    drawCard(2, "PI LINK", value, colour, detail);
    drawnPiLink_ = value + detail;
}

void Display::tick() {
    if (!ready_ || !onStatusScreen_) return;
    if (millis() - lastTickMs_ < 1000) return;
    lastTickMs_ = millis();

    // Battery: only repaint on a real change, so the card is not rewritten
    // every second over an unchanged value.
    if (battValid_ != drawnBattValid_ ||
        fabsf(battVolts_ - drawnBattVolts_) > 0.01f) {
        drawBatteryRow();
    }

    // Pi link: the detail line carries the age, so compare value and detail
    // together.
    String want;
    if (!piSeen_) {
        want = "WAITINGno message from the Pi yet";
    } else {
        const uint32_t age = millis() - piLastMs_;
        if (age > PI_LINK_STALE_MS) {
            char s[24];
            snprintf(s, sizeof(s), "quiet for %lus",
                     (unsigned long)(age / 1000));
            want = String("QUIET") + s;
        } else {
            want = "UP";
        }
    }
    if (want != drawnPiLink_) {
        drawPiLinkRow();
    }
}

void Display::showScan(const String& analyte, const String& status,
                       float peakCurrentUA, float peakVoltageV,
                       float reVoltageV) {
    if (!ready_) return;
    onStatusScreen_ = false;
    onImage_ = false;
    drawFrame("SCAN RESULT");

    // A sweep that saturated or found no signal is not a measurement. The
    // status rides with the analyte and the peak is withheld, so nobody
    // writes down a number taken off a flat curve.
    const bool valid = (status == "OK");
    drawCard(0, "ANALYTE", analyte, C_TEXT,
             valid ? "sweep valid" : status);

    char v[24];
    if (valid) {
        snprintf(v, sizeof(v), "%.2f uA", peakCurrentUA);
        char d[24];
        snprintf(d, sizeof(d), "at E = %.3f V", peakVoltageV);
        drawCard(1, "PEAK CURRENT", v, C_TEXT, d);
    } else {
        drawCard(1, "PEAK CURRENT", "--", C_LABEL, "no valid peak");
    }

    snprintf(v, sizeof(v), "%.3f V", reVoltageV);
    drawCard(2, "REFERENCE", v, C_LABEL, "RE vs working electrode");

    drawFooter("EMX-2026-RICEBOT-02");
}

void Display::showFault(const String& reason) {
    if (!ready_) return;
    onStatusScreen_ = false;
    onImage_ = false;
    tft_.fillScreen(C_BG);
    const Layout L = layoutFor(tft_.width(), tft_.height());
    tft_.fillRect(0, 0, tft_.width(), HEADER_H, C_FAULT);
    tft_.setTextColor(C_TEXT);
    tft_.setTextSize(L.titleSize);
    tft_.setCursor(MARGIN, (HEADER_H - L.titleSize * 8) / 2);
    tft_.print("FAULT");

    // The reason is free text of unknown length, so it stays at size 2: at
    // 12 px a character a 240 px screen holds 19 of them, and a fault message
    // that runs off the edge is worse than a small one.
    tft_.setTextSize(2);
    tft_.setTextColor(C_TEXT);
    tft_.setCursor(MARGIN, HEADER_H + 30);
    tft_.print(reason);

    drawFooter("EMX-2026-RICEBOT-02");
}

// ----- screens sent by the Pi --------------------------------------------
//
// The Pi runs the cameras, the AI and the advice table, so after a scan it is
// the Pi that knows what to show. It sends each screen as one CMD:SHOW line
// (see uart_comm.h); these functions only lay it out. Text arrives as plain
// ASCII, already trimmed by the Pi to fit the 512-byte line limit.

static uint16_t toneColour(char tone) {
    switch (tone) {
        case 'G': return C_OK;
        case 'Y': return C_WARN;
        case 'R': return C_FAULT;
        default:  return C_LABEL;
    }
}

void Display::drawHeader(const String& title, uint16_t bar, uint16_t ink) {
    const Layout L = layoutFor(tft_.width(), tft_.height());
    tft_.fillScreen(C_BG);
    tft_.fillRect(0, 0, tft_.width(), HEADER_H, bar);
    tft_.setTextColor(ink);
    // Size 3 (18 px a character) when the title fits across, else size 2.
    uint8_t ts = L.titleSize;
    while (ts > 2 && (int16_t)title.length() * 6 * ts > tft_.width() - 2 * MARGIN) ts--;
    tft_.setTextSize(ts);
    tft_.setCursor(MARGIN, (HEADER_H - 8 * ts) / 2);
    tft_.print(title);
}

int16_t Display::printWrapped(const String& text, int16_t x, int16_t y,
                              uint8_t size, uint16_t colour, uint8_t maxLines,
                              int16_t yMax) {
    const int16_t charW = 6 * size, lineH = 8 * size + 4;
    const int16_t perLine = max<int16_t>(1, (tft_.width() - MARGIN - x) / charW);
    tft_.setTextSize(size);
    tft_.setTextColor(colour);

    String rest = text;
    rest.trim();
    uint8_t lines = 0;
    while (rest.length() && lines < maxLines && y + lineH <= yMax) {
        int cut = rest.length();
        if (cut > perLine) {
            cut = rest.lastIndexOf(' ', perLine);
            if (cut <= 0) cut = perLine;          // one long word: hard break
        }
        tft_.setCursor(x, y);
        tft_.print(rest.substring(0, cut));
        rest = rest.substring(cut);
        rest.trim();
        y += lineH;
        lines++;
    }
    return y;
}

void Display::drawSimBanner() {
    const int16_t h = 22, y = tft_.height() - h;
    tft_.fillRect(0, y, tft_.width(), h, C_WARN);
    tft_.setTextSize(2);
    tft_.setTextColor(ILI9341_BLACK);
    tft_.setCursor(MARGIN, y + 3);
    tft_.print("SIMULATED DATA");
}

void Display::showPiStatus(const String& title, const String keys[],
                           const String values[], uint8_t n) {
    if (!ready_) return;
    onStatusScreen_ = false;
    onImage_ = false;
    drawHeader(title.length() ? title : String("RICE SCANNER"), C_BAR, C_TEXT);
    // Values in size 3 (18 px a character) where the screen is wide enough:
    // 16 characters across 320 px, and four label/value pairs still fit
    // above the footer. A 240 px screen keeps size 2.
    // Labels at size 2 (16 px tall) so they read at arm's length. Values at
    // size 3 while three rows fit (16 + 24 px plus gaps, about 50 px each);
    // a fourth row steps the values down to size 2 rather than dropping it.
    const bool wide = tft_.width() >= 300;
    const uint8_t lSize = wide ? 2 : 1;
    const uint8_t vSize = (wide && n <= 3) ? 3 : 2;
    int16_t y = HEADER_H + 8;
    const int16_t yMax = tft_.height() - FOOTER_H;
    for (uint8_t i = 0; i < n && y < yMax - (8 * lSize + 8 * vSize + 4); i++) {
        tft_.setTextSize(lSize);
        tft_.setTextColor(C_LABEL);
        tft_.setCursor(MARGIN, y);
        String k = keys[i];
        k.toUpperCase();
        tft_.print(k);
        y = printWrapped(values[i], MARGIN, y + 8 * lSize + 3, vSize, C_TEXT, 2, yMax) + 3;
    }
    drawFooter("EMX-2026-RICEBOT-02");
}

void Display::showPiResult(const String& label, int percent, char tone, bool sim,
                           const String keys[], const String values[], uint8_t n) {
    if (!ready_) return;
    onStatusScreen_ = false;
    onImage_ = false;
    const uint16_t accent = toneColour(tone);
    drawHeader("SCAN RESULT", accent, ILI9341_BLACK);
    const int16_t yMax = tft_.height() - (sim ? 22 : 4);

    // The diagnosis in the largest type that still fits: size 3 holds 12
    // characters across 240 px, so "Bacterial leaf blight" wraps to two lines.
    // The diagnosis is the one thing that must read from a distance: size 4
    // (24 px a character, 12 across) when it fits on one line, else size 3.
    const uint8_t dSize = (tft_.width() >= 300 && label.length() <= 12) ? 4 : 3;
    int16_t y = printWrapped(label, MARGIN, HEADER_H + 10, dSize, C_TEXT, 3, yMax) + 4;

    percent = constrain(percent, 0, 100);
    tft_.setTextSize(2);
    tft_.setTextColor(C_LABEL);
    tft_.setCursor(MARGIN, y + 4);
    tft_.print("CONFIDENCE");
    tft_.setTextSize(3);
    tft_.setTextColor(C_TEXT);
    const String pct = String(percent) + "%";
    tft_.setCursor(tft_.width() - MARGIN - pct.length() * 18, y);
    tft_.print(pct);
    y += 28;
    const int16_t barW = tft_.width() - 2 * MARGIN;
    tft_.fillRoundRect(MARGIN, y, barW, 12, 6, C_RULE);
    if (percent > 0) {
        tft_.fillRoundRect(MARGIN, y, max<int16_t>(12, barW * percent / 100), 12, 6, accent);
    }
    y += 20;

    // Detail rows at size 2: label left, value right-aligned.
    for (uint8_t i = 0; i < n && y + 16 <= yMax; i++) {
        tft_.setTextSize(2);
        tft_.setTextColor(C_LABEL);
        tft_.setCursor(MARGIN, y);
        tft_.print(keys[i]);
        tft_.setTextColor(C_TEXT);
        tft_.setCursor(tft_.width() - MARGIN - values[i].length() * 12, y);
        tft_.print(values[i]);
        y += 21;
    }
    if (sim) drawSimBanner();
}

void Display::showPiAdvice(const String& title, char tone, bool reviewed, bool sim,
                           const String actions[], uint8_t n) {
    if (!ready_) return;
    onStatusScreen_ = false;
    onImage_ = false;
    const uint16_t accent = toneColour(tone);
    // "Draft" rides in the header instead of a line of its own, so the
    // actions get the whole screen.
    drawHeader(reviewed ? "WHAT TO DO" : "WHAT TO DO - DRAFT", accent, ILI9341_BLACK);
    const int16_t yMax = tft_.height() - (sim ? 24 : 4);

    // Everything at size 2 (12 x 16 px a character): four two-line actions
    // fill the 320 x 240 screen exactly. With fewer actions the title gets
    // size 3.
    const bool wide = tft_.width() >= 300;
    const uint8_t tSize = (wide && n <= 3 && title.length() <= 16) ? 3 : 2;
    const uint8_t aSize = wide ? 2 : 1;
    int16_t y = printWrapped(title, MARGIN, HEADER_H + 6, tSize, C_TEXT, 2, yMax) + 2;
    for (uint8_t i = 0; i < n && y + 8 * aSize <= yMax; i++) {
        // Numbered dot, then the action wrapped beside it.
        tft_.fillCircle(MARGIN + 8, y + 7, 9, accent);
        tft_.setTextSize(aSize);
        tft_.setTextColor(ILI9341_BLACK);
        tft_.setCursor(MARGIN + 3, y + (aSize == 2 ? 0 : 3));
        tft_.print(i + 1);
        y = printWrapped(actions[i], MARGIN + 24, y, aSize, C_TEXT, 3, yMax) + 2;
    }
    if (sim) drawSimBanner();
}

void Display::showPiWarning(const String& title, const String& message) {
    if (!ready_) return;
    onStatusScreen_ = false;
    onImage_ = false;
    drawHeader(title, C_WARN, ILI9341_BLACK);
    printWrapped(message, MARGIN, HEADER_H + 16, 2, C_TEXT, 10,
                 tft_.height() - FOOTER_H);
    drawFooter("EMX-2026-RICEBOT-02");
}

// ----- camera frames sent by the Pi (CMD:IMG) -----------------------------
//
// JPEGDEC hands back the picture one MCU row at a time as RGB565, and each
// block goes straight to the panel's window. Nothing the size of a frame is
// ever held in RAM: 320 x 240 x 2 bytes would be 150 KB.

static JPEGDEC*      s_jpeg = nullptr;
static HandheldPanel* s_tft = nullptr;

static int jpegToPanel(JPEGDRAW* p) {
    s_tft->drawRGBBitmap(p->x, p->y, p->pPixels, p->iWidth, p->iHeight);
    return 1;   // keep decoding
}

static const int16_t CAPTION_H = 16;

bool Display::showJpeg(const uint8_t* data, size_t len, const String& caption) {
    if (!ready_) return false;
    if (!s_jpeg) s_jpeg = new JPEGDEC();   // ~17 KB, allocated on first use
    s_tft = &tft_;

    if (!s_jpeg->openRAM(const_cast<uint8_t*>(data), (int)len, jpegToPanel)) {
        return false;
    }
    const int w = s_jpeg->getWidth(), h = s_jpeg->getHeight();
    // A different screen was up: clear whatever the frame will not cover.
    if (!onImage_ && (w < tft_.width() || h < tft_.height())) {
        tft_.fillScreen(C_BG);
        imageCaption_ = "\x01";   // force the strip to be drawn
    }
    const bool ok = s_jpeg->decode(0, 0, 0) == 1;
    s_jpeg->close();

    onStatusScreen_ = false;
    onImage_ = true;

    const String strip = keysSet_ ? keys_[0] + "|" + keys_[1] + "|" + keys_[2] : caption;
    if (keysSet_ && strip != imageCaption_ && h <= tft_.height() - CAPTION_H) {
        drawKeys(tft_.height() - CAPTION_H, CAPTION_H, C_BAR);
        imageCaption_ = strip;
    } else if (!keysSet_ && caption != imageCaption_ && h <= tft_.height() - CAPTION_H) {
        const int16_t y = tft_.height() - CAPTION_H;
        tft_.fillRect(0, y, tft_.width(), CAPTION_H, C_BAR);
        tft_.setTextSize(2);
        tft_.setTextColor(C_TEXT);
        tft_.setCursor(4, y + 1);
        tft_.print(caption.substring(0, (tft_.width() - 8) / 12));
        imageCaption_ = caption;
    }
    return ok;
}
