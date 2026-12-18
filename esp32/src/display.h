#ifndef DISPLAY_H
#define DISPLAY_H

// =============================================================
// 2.4" ILI9341 TFT (240x320) on VSPI — operator display
//
// The panel shows what the handheld is doing while it is out in
// a field with no laptop attached: whether the analog front end
// came up, whether the Pi is answering, the battery, and the
// result of the last sweep.
//
// begin() VERIFIES the panel instead of assuming it. This is not
// defensive habit, it is the lesson of a day lost to a white
// screen: a panel whose CS lands on the wrong pin behaves exactly
// like a healthy one from the firmware's side. Every write is
// accepted, the backlight is bright, MOSI, SCK, DC and RESET are
// all perfect, and the controller never reads a single command
// because it is never selected. Only a read-back tells the
// difference, so begin() does one and reports what it found.
// =============================================================

#include <Arduino.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>
#include "config.h"

// The handheld's panel is 320 x 240 glass that reads upright with no
// row/column exchange, so the library's portrait size (240 x 320) for
// rotations 0 and 2 is wrong for it. Left alone, the right 80 px are never
// written (random noise) and the bottom 80 px fall off the glass. This keeps
// the library's MADCTL and only corrects the size it lays out against.
class HandheldPanel : public Adafruit_ILI9341 {
public:
    using Adafruit_ILI9341::Adafruit_ILI9341;
    void setRotation(uint8_t r) override {
        Adafruit_ILI9341::setRotation(r);
#if TFT_NATIVE_LANDSCAPE
        if ((r & 1) == 0) { _width = 320; _height = 240; }
        else              { _width = 240; _height = 320; }
#endif
#if TFT_PANEL_RGB
        // The library always sets MADCTL's BGR bit. This glass is wired
        // R-G-B, so with the bit set red and blue trade places: a rice blast
        // result (red) came up blue and the amber warning bar came up cyan.
        // Same MADCTL as the library, BGR bit cleared.
        static const uint8_t m[4] = {0x40, 0x20, 0x80, 0xE0};   // MX, MV, MY, MX|MY|MV
        uint8_t v = m[r & 3];
        sendCommand(0x36, &v, 1);                               // ILI9341_MADCTL
#endif
    }
};

class Display {
public:
    Display();

    // Brings the panel up and reads RDDPM / RDDCOLMOD / RDDSDR back out of
    // it. Returns true only when the controller actually answered. Needs the
    // SDO (MISO) wire: without it every read is 0x00 or 0xFF and this
    // returns false even on a working panel, which is the honest answer --
    // an unverifiable display is not a working one.
    bool begin();

    // Turns the panel. 0 and 2 are portrait (240 x 320), 1 and 3 landscape
    // (320 x 240); 2 and 3 are the same two orientations upside down. Which
    // one reads the right way up depends on how the panel is mounted, which
    // the firmware cannot know, so this is live rather than compile-time: set
    // it over USB serial, see the screen turn, then bake the number that
    // worked into TFT_ROTATION. Redraws whatever screen is showing, because a
    // rotate without a repaint leaves the old pixels in the new geometry.
    void setRotation(uint8_t r);
    uint8_t rotation() const { return rotation_; }

    bool    ready()     const { return ready_; }
    uint8_t powerMode() const { return powerMode_; }
    uint8_t pixelFmt()  const { return pixelFmt_; }
    uint8_t selfDiag()  const { return selfDiag_; }

    // One line naming what the read-back said, for the boot log and for
    // CMD:STATUS. Safe to call whether or not the panel answered.
    String  diagnostic() const;

    // ----- screens -----
    void showBoot();
    void showStatus();
    void showScan(const String& analyte, const String& status,
                  float peakCurrentUA, float peakVoltageV, float reVoltageV);
    void showFault(const String& reason);

    // ----- screens the Pi sends over UART (CMD:SHOW:...) -----
    // The Pi owns the cameras, the AI and the advice, so it decides what the
    // operator sees after a scan; these only draw it. tone is one of
    // 'G' (green), 'Y' (amber), 'R' (red), 'N' (neutral). sim marks a screen
    // built from simulated data, which must never look like a real reading.
    void showPiStatus(const String& title, const String keys[],
                      const String values[], uint8_t n);
    void showPiResult(const String& label, int percent, char tone, bool sim,
                      const String keys[], const String values[], uint8_t n);
    void showPiAdvice(const String& title, char tone, bool reviewed, bool sim,
                      const String actions[], uint8_t n);
    void showPiWarning(const String& title, const String& message);

    // A camera frame from the Pi (CMD:IMG): a baseline JPEG, drawn at the
    // top-left, with the caption in a strip underneath. The strip is only
    // repainted when the caption changes or the previous screen was not a
    // frame, so a live preview does not flicker. Returns false if the JPEG
    // would not decode.
    bool showJpeg(const uint8_t* data, size_t len, const String& caption);

    // What the three buttons do on the current screen (CMD:SHOW:KEYS), drawn
    // along the bottom edge under the buttons: left, middle (red), right.
    // Once set they replace the footer text and the preview caption.
    void setKeys(const String& left, const String& mid, const String& right);

    // ----- state the status screen draws -----
    void setAfe(bool adcOk, bool dacOk);
    void setBattery(float volts, bool valid);
    void notePiMessage();                 // called whenever the Pi says anything

    // Repaints the rows that go stale on their own -- the Pi-link age and the
    // battery -- without redrawing the whole screen. Rate-limited internally,
    // and each row is only touched when its value actually changed, so this is
    // safe to call from loop() and does not flicker.
    void tick();

private:
    void drawKeys(int16_t y, int16_t h, uint16_t bg);
    String keys_[3];
    bool   keysSet_ = false;
    void drawFrame(const char* title);

    // One card: small grey label, large value, optional detail line. Clears
    // its own band, so a single card can be repainted without redrawing the
    // screen -- which is what keeps the battery and link cards from flickering
    // once a second.
    void drawCard(uint8_t index, const char* label, const String& value,
                  uint16_t colour, const String& detail = "");
    void drawFooter(const String& text);

    // Header bar in a given colour, title in dark or light text to match.
    void drawHeader(const String& title, uint16_t bar, uint16_t ink);
    // Word-wraps text at the given size inside [x, width - MARGIN]; returns
    // the y under the last line drawn. Stops at maxLines or at yMax.
    int16_t printWrapped(const String& text, int16_t x, int16_t y,
                         uint8_t size, uint16_t colour, uint8_t maxLines,
                         int16_t yMax);
    void drawSimBanner();

    void drawBatteryRow();
    void drawPiLinkRow();

    HandheldPanel tft_;

    bool     ready_;
    uint8_t  powerMode_;
    uint8_t  madctl_;
    uint8_t  pixelFmt_;
    uint8_t  selfDiag_;

    bool     adcOk_, dacOk_;
    float    battVolts_;
    bool     battValid_;
    bool     piSeen_;
    uint32_t piLastMs_;

    uint8_t  rotation_;
    bool     onStatusScreen_;
    bool     onImage_;                // last screen drawn was a camera frame
    String   imageCaption_;           // caption currently in the strip
    uint32_t lastTickMs_;

    // Last values actually painted, so tick() can leave a row alone when
    // nothing about it has changed.
    float    drawnBattVolts_;
    bool     drawnBattValid_;
    String   drawnPiLink_;
};

#endif // DISPLAY_H
