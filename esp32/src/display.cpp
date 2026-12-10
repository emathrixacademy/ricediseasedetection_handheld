#include "display.h"
#include "config.h"

// Palette. Dark background so the panel is readable in the field without the
// backlight at full brightness, and so a white screen means "broken" rather
// than "idle" -- the failure that cost a day was invisible precisely because
// white is what an unwritten ILI9341 shows.
static const uint16_t C_BG      = ILI9341_BLACK;
static const uint16_t C_BAR     = 0x001F;   // deep blue header
static const uint16_t C_TEXT    = ILI9341_WHITE;
static const uint16_t C_LABEL   = 0x8410;   // grey
static const uint16_t C_OK      = 0x07E0;   // green
static const uint16_t C_WARN    = 0xFD20;   // amber
static const uint16_t C_FAULT   = 0xF800;   // red

static const int16_t ROW_H  = 26;
static const int16_t ROW_0  = 52;

// Where the value column starts. At size 2 a character is 12 px wide, so the
// longest label ("  ADC/DAC", 9 characters from x=8) ends at 116 px and the
// longest value ("0x49/0x60", 9 characters) needs 108 px after it. On a 240 px
// portrait screen those only both fit if the column starts at 120; on a 320 px
// landscape one there is room to let it breathe.
static int16_t valueX(int16_t screenWidth) {
    return screenWidth < TFT_NARROW_PX ? 120 : 150;
}

Display::Display()
    : tft_(TFT_CS_PIN, TFT_DC_PIN, TFT_RST_PIN),
      ready_(false),
      powerMode_(0), madctl_(0), pixelFmt_(0), selfDiag_(0),
      adcOk_(false), dacOk_(false),
      battVolts_(0.0f), battValid_(false),
      piSeen_(false), piLastMs_(0),
      rotation_(TFT_ROTATION),
      onStatusScreen_(false), lastTickMs_(0),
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
    // Force the self-updating rows to redraw too by clearing what we believe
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

String Display::diagnosticShort() const {
    // The full line is 53 characters, which at 6 px each runs off a 240 px
    // portrait screen. madctl is the one value that says nothing about health,
    // so it is what gets dropped.
    char buf[48];
    snprintf(buf, sizeof(buf), "pwr 0x%02X pix 0x%02X diag 0x%02X",
             powerMode_, pixelFmt_, selfDiag_);
    return String(buf);
}

// ----- drawing helpers ----------------------------------------------------

void Display::drawFrame(const char* title) {
    tft_.fillScreen(C_BG);
    tft_.fillRect(0, 0, tft_.width(), 34, C_BAR);
    tft_.setTextColor(C_TEXT);
    tft_.setTextSize(2);
    tft_.setCursor(8, 9);
    tft_.print(title);
}

void Display::drawRow(int16_t y, const char* label, const String& value,
                      uint16_t colour) {
    tft_.fillRect(0, y - 2, tft_.width(), ROW_H, C_BG);
    tft_.setTextSize(2);
    tft_.setTextColor(C_LABEL);
    tft_.setCursor(8, y);
    tft_.print(label);
    tft_.setTextColor(colour);
    tft_.setCursor(valueX(tft_.width()), y);
    tft_.print(value);
}

void Display::drawRow(int16_t y, const char* label, const char* value,
                      uint16_t colour) {
    drawRow(y, label, String(value), colour);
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
    tft_.fillScreen(C_BG);
    tft_.setTextColor(C_TEXT);
    tft_.setTextSize(3);
    tft_.setCursor(10, 70);
    tft_.print("RICEBOT");
    tft_.setTextSize(2);
    tft_.setTextColor(C_LABEL);
    tft_.setCursor(10, 110);
    tft_.print("EMX-2026-02");
    tft_.setCursor(10, 140);
    tft_.print("starting...");
}

void Display::showStatus() {
    if (!ready_) return;
    drawFrame("STATUS");
    onStatusScreen_ = true;

    const bool afe = adcOk_ && dacOk_;
    drawRow(ROW_0 + 0 * ROW_H, "Front end",
            afe ? "READY" : "FAULT", afe ? C_OK : C_FAULT);

    // Name the half that failed: "FAULT" alone sends someone probing the
    // whole analog board.
    if (!afe) {
        String which;
        if (!adcOk_ && !dacOk_) which = "ADC+DAC";
        else if (!adcOk_)       which = "ADS1115";
        else                    which = "MCP4725";
        drawRow(ROW_0 + 1 * ROW_H, "  failed", which, C_FAULT);
    } else {
        drawRow(ROW_0 + 1 * ROW_H, "  ADC/DAC", "0x49/0x60", C_LABEL);
    }

    drawBatteryRow();
    drawPiLinkRow();

    // Footer: the panel's own read-back, plus the rotation currently in use so
    // the number that looks right can simply be read off the glass.
    tft_.setTextSize(1);
    tft_.setTextColor(C_LABEL);
    tft_.setCursor(8, tft_.height() - 14);
    tft_.print("rot ");
    tft_.print(rotation_);
    tft_.print("  ");
    tft_.print(tft_.width() < TFT_NARROW_PX ? diagnosticShort() : diagnostic());
}

void Display::drawBatteryRow() {
    const int16_t y = ROW_0 + 2 * ROW_H;
    if (!battValid_) {
        // No reading is not 0.00 V. Saying so keeps a dead ADC, or a device
        // nobody has asked for a battery reading yet, from presenting as a
        // flat cell.
        drawRow(y, "Battery", "--", C_LABEL);
    } else {
        char b[12];
        snprintf(b, sizeof(b), "%.2f V", battVolts_);
        // 3.7 V LiPo: below 3.4 V it is nearly empty.
        drawRow(y, "Battery", b,
                battVolts_ < 3.40f ? C_FAULT
                                   : (battVolts_ < 3.60f ? C_WARN : C_OK));
    }
    drawnBattVolts_ = battVolts_;
    drawnBattValid_ = battValid_;
}

void Display::drawPiLinkRow() {
    const int16_t y = ROW_0 + 3 * ROW_H;
    String value;
    uint16_t colour;

    if (!piSeen_) {
        value  = "waiting";
        colour = C_WARN;
    } else {
        const uint32_t age = millis() - piLastMs_;
        if (age > PI_LINK_STALE_MS) {
            char s[16];
            snprintf(s, sizeof(s), "%lus quiet", (unsigned long)(age / 1000));
            value  = s;
            colour = C_WARN;
        } else {
            value  = "up";
            colour = C_OK;
        }
    }

    drawRow(y, "Pi link", value, colour);
    drawnPiLink_ = value;
}

void Display::tick() {
    if (!ready_ || !onStatusScreen_) return;
    if (millis() - lastTickMs_ < 1000) return;
    lastTickMs_ = millis();

    // Battery: only repaint on a real change, so the row is not rewritten
    // every second over an unchanged value.
    if (battValid_ != drawnBattValid_ ||
        fabsf(battVolts_ - drawnBattVolts_) > 0.01f) {
        drawBatteryRow();
    }

    // Pi link: the text itself carries the age, so compare the text.
    String want;
    if (!piSeen_) {
        want = "waiting";
    } else {
        const uint32_t age = millis() - piLastMs_;
        if (age > PI_LINK_STALE_MS) {
            char s[16];
            snprintf(s, sizeof(s), "%lus quiet", (unsigned long)(age / 1000));
            want = s;
        } else {
            want = "up";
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
    drawFrame("SCAN RESULT");

    drawRow(ROW_0 + 0 * ROW_H, "Analyte", analyte, C_TEXT);

    // A sweep that saturated or found no signal is not a measurement. Colour
    // and word both say so, so nobody writes down a peak from a flat curve.
    const bool valid = (status == "OK");
    drawRow(ROW_0 + 1 * ROW_H, "Status", status, valid ? C_OK : C_WARN);

    char v[16];
    if (valid) {
        snprintf(v, sizeof(v), "%.2f uA", peakCurrentUA);
        drawRow(ROW_0 + 2 * ROW_H, "Peak", v, C_TEXT);
        snprintf(v, sizeof(v), "%.3f V", peakVoltageV);
        drawRow(ROW_0 + 3 * ROW_H, "at E", v, C_TEXT);
    } else {
        drawRow(ROW_0 + 2 * ROW_H, "Peak", "--", C_LABEL);
        drawRow(ROW_0 + 3 * ROW_H, "at E", "--", C_LABEL);
    }

    snprintf(v, sizeof(v), "%.3f V", reVoltageV);
    drawRow(ROW_0 + 4 * ROW_H, "RE", v, C_LABEL);
}

void Display::showFault(const String& reason) {
    if (!ready_) return;
    onStatusScreen_ = false;
    tft_.fillScreen(C_BG);
    tft_.fillRect(0, 0, tft_.width(), 34, C_FAULT);
    tft_.setTextColor(C_TEXT);
    tft_.setTextSize(2);
    tft_.setCursor(8, 9);
    tft_.print("FAULT");
    tft_.setTextColor(C_TEXT);
    tft_.setCursor(8, 60);
    tft_.print(reason);
}
