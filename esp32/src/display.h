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
    void drawFrame(const char* title);

    // One card: small grey label, large value, optional detail line. Clears
    // its own band, so a single card can be repainted without redrawing the
    // screen -- which is what keeps the battery and link cards from flickering
    // once a second.
    void drawCard(uint8_t index, const char* label, const String& value,
                  uint16_t colour, const String& detail = "");
    void drawFooter(const String& text);

    void drawBatteryRow();
    void drawPiLinkRow();

    Adafruit_ILI9341 tft_;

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
    uint32_t lastTickMs_;

    // Last values actually painted, so tick() can leave a row alone when
    // nothing about it has changed.
    float    drawnBattVolts_;
    bool     drawnBattValid_;
    String   drawnPiLink_;
};

#endif // DISPLAY_H
