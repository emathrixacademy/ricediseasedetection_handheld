// =============================================================
// Handheld Rice Disease Scanner - ESP32 firmware entry point
//
// The ESP32 acts as the biosensor controller: it drives the
// potentiostat (MCP4725 DAC + ADS1115 ADC), reads buttons and
// battery, and talks to a Raspberry Pi over UART2.
// =============================================================

#include <Arduino.h>
#include <Wire.h>

#include "config.h"
#include "adc_reader.h"
#include "potentiostat.h"
#include "buttons.h"
#include "led.h"
#include "uart_comm.h"
#include "display.h"

// ----- Global subsystem instances -----
ADCReader    adc;
Potentiostat potentiostat(adc);
Buttons      buttons;
Led          led;
UartComm     uart;
Display      display;

// ----- Analog front-end readiness -----
// Latched at boot. A failed ADC or DAC init must never present as a healthy
// device: without these flags the firmware answers DATA:STATUS:OK and returns
// 0.00 uA scans, which look like real measurements of an inert sample.
static bool adcReady = false;
static bool dacReady = false;
static bool afeReady = false;

// Reason string for CMD:STATUS when the front end is degraded.
static String afeFaultReason() {
    if (!adcReady && !dacReady) return "ADC_AND_DAC_INIT";
    if (!adcReady)              return "ADC_INIT";
    if (!dacReady)              return "DAC_INIT";
    return "";
}

// Perform a DPV scan for one analyte and report the result to the Pi.
// The reading carries its own validity status (OK / SATURATED / NO_SIGNAL);
// the Pi decides what to do with an invalid one.
static void handleScan(const DPVProfile& profile) {
    // Refuse to sweep with a dead front end rather than returning zeros.
    if (!afeReady) {
        uart.sendError("AFE_NOT_READY:" + afeFaultReason());
        return;
    }

    DPVResult r = potentiostat.runDPV(profile);
    if (r.ok) {
        uart.sendBiosensor(r.analyte, r.status, r.peakCurrentUA,
                           r.peakVoltageV, r.reVoltageV, r.rawJson);
        display.showScan(r.analyte, r.status, r.peakCurrentUA,
                         r.peakVoltageV, r.reVoltageV);
    } else {
        uart.sendError("DPV_FAILED");
        display.showFault("DPV sweep failed");
    }
}

// ----- screens the Pi sends (CMD:SHOW:...) -----
//
// Fields are separated by '|'. The Pi strips '|' and newlines out of the text
// it sends, so a field never contains one. No reply is sent: a screen is not
// a measurement, and an extra line would land in the middle of whatever the
// Pi is waiting for next.
static const uint8_t SHOW_MAX_FIELDS = 12;

static uint8_t splitFields(const String& s, String out[], uint8_t maxOut) {
    uint8_t n = 0;
    int start = 0;
    while (n < maxOut) {
        const int bar = s.indexOf('|', start);
        out[n++] = (bar < 0) ? s.substring(start) : s.substring(start, bar);
        if (bar < 0) break;
        start = bar + 1;
    }
    return n;
}

// "key=value" -> key, value. A field without '=' is all value.
static void splitPair(const String& f, String& k, String& v) {
    const int eq = f.indexOf('=');
    if (eq < 0) { k = ""; v = f; return; }
    k = f.substring(0, eq);
    v = f.substring(eq + 1);
}

static void handleShow(const String& rest) {
    String f[SHOW_MAX_FIELDS];
    String keys[SHOW_MAX_FIELDS], values[SHOW_MAX_FIELDS];

    if (rest == "HOME") {
        display.showStatus();
    } else if (rest.startsWith("STATUS:")) {
        // CMD:SHOW:STATUS:<title>|<key>=<value>|...
        const uint8_t n = splitFields(rest.substring(7), f, SHOW_MAX_FIELDS);
        uint8_t m = 0;
        for (uint8_t i = 1; i < n; i++, m++) splitPair(f[i], keys[m], values[m]);
        display.showPiStatus(f[0], keys, values, m);
    } else if (rest.startsWith("RESULT:")) {
        // CMD:SHOW:RESULT:<label>|<percent>|<tone>|<sim 0/1>|<key>=<value>|...
        const uint8_t n = splitFields(rest.substring(7), f, SHOW_MAX_FIELDS);
        if (n < 4) { uart.sendError("BAD_SHOW"); return; }
        uint8_t m = 0;
        for (uint8_t i = 4; i < n; i++, m++) splitPair(f[i], keys[m], values[m]);
        display.showPiResult(f[0], f[1].toInt(), f[2].length() ? f[2][0] : 'N',
                             f[3] == "1", keys, values, m);
    } else if (rest.startsWith("ADVICE:")) {
        // CMD:SHOW:ADVICE:<title>|<tone>|<reviewed 0/1>|<sim 0/1>|<action>|...
        const uint8_t n = splitFields(rest.substring(7), f, SHOW_MAX_FIELDS);
        if (n < 4) { uart.sendError("BAD_SHOW"); return; }
        display.showPiAdvice(f[0], f[1].length() ? f[1][0] : 'N', f[2] == "1",
                             f[3] == "1", &f[4], n - 4);
    } else if (rest.startsWith("KEYS:")) {
        // CMD:SHOW:KEYS:<left>|<middle>|<right>  (button labels, no redraw of the screen)
        const uint8_t n = splitFields(rest.substring(5), f, 3);
        display.setKeys(f[0], n > 1 ? f[1] : String(""), n > 2 ? f[2] : String(""));
    } else if (rest.startsWith("WARNING:")) {
        // CMD:SHOW:WARNING:<title>|<message>
        const uint8_t n = splitFields(rest.substring(8), f, 2);
        display.showPiWarning(f[0], n > 1 ? f[1] : String(""));
    } else {
        uart.sendError("BAD_SHOW");
    }
}

// ----- camera frames (CMD:IMG:<len>:<caption>, then <len> JPEG bytes) -----
//
// The payload is read straight out of Serial2 right after its header line,
// so it never passes through the line reader. Always answered, because the
// Pi waits for the reply before it sends the next frame.
static uint8_t imgBuf[IMG_MAX_BYTES];

static void handleImage(const String& rest) {
    const int colon = rest.indexOf(':');
    const long len = (colon < 0 ? rest : rest.substring(0, colon)).toInt();
    const String caption = colon < 0 ? String("") : rest.substring(colon + 1);
    // Give the link about twice the time the bytes need at full speed.
    const uint32_t quietMs = 200;

    if (len <= 0 || len > IMG_MAX_BYTES) {
        if (len > 0) uart.readExact(nullptr, (size_t)len, quietMs);  // skip it
        uart.sendError("IMG_SIZE");
        return;
    }
    if (!uart.readExact(imgBuf, (size_t)len, quietMs)) {
        uart.sendError("IMG_TIMEOUT");
        return;
    }
    if (display.showJpeg(imgBuf, (size_t)len, caption)) {
        uart.sendImageAck();
    } else {
        uart.sendError("IMG_DECODE");
    }
}

// Dispatch a single command line from the Pi.
static void dispatch(const String& cmd) {
    if (cmd.startsWith("CMD:IMG:")) {
        handleImage(cmd.substring(8));
    } else if (cmd.startsWith("CMD:SHOW:")) {
        handleShow(cmd.substring(9));
    } else if (cmd == "CMD:SCAN" || cmd == "CMD:SCAN:H2O2") {
        handleScan(DPV_H2O2);
    } else if (cmd == "CMD:SCAN:NO3") {
        handleScan(DPV_NO3);
    } else if (cmd == "CMD:BATTERY") {
        if (!adcReady) {
            uart.sendError("AFE_NOT_READY:ADC_INIT");
        } else {
            const float v = adc.readBattery();
            uart.sendBattery(v);
            display.setBattery(v, true);
        }
    } else if (cmd == "CMD:LED:ON") {
        led.on();
        uart.sendStatusOk();
    } else if (cmd == "CMD:LED:OFF") {
        led.off();
        uart.sendStatusOk();
    } else if (cmd == "CMD:LED:BLINK") {
        led.blink();
        uart.sendStatusOk();
    } else if (cmd == "CMD:STATUS") {
        // OK is only permitted when every subsystem initialised.
        if (afeReady) {
            uart.sendStatusOk();
        } else {
            uart.sendStatusDegraded(afeFaultReason());
        }
        display.showStatus();
    } else {
        uart.sendError("UNKNOWN_CMD");
    }
}

void setup() {
    // Debug serial over USB.
    Serial.begin(DEBUG_BAUD);
    Serial.println("[BOOT] Rice disease scanner controller starting...");

    // UART link to the Raspberry Pi.
    //
    // On the bench rig the TFT's DC and RESET sit on GPIO16/17, which ARE
    // UART2. Starting UART2 there puts the serial peripheral and the display
    // driver on the same two pins, both claiming them through the GPIO matrix.
    // It happens to work -- display.begin() runs last and wins -- but it is
    // two subsystems fighting over a wire, so the bench build simply does not
    // start the link it has no pins for.
#ifdef TFT_BENCH_WIRING
    Serial.println("[BOOT] bench wiring: UART2 not started, GPIO16/17 are the "
                   "TFT's DC and RESET. No link to the Pi in this build.");
#else
    uart.begin();
#endif

    // I2C bus for DAC and ADC.
    Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN, I2C_FREQ_HZ);

    // List everything on the I2C bus, so a missing chip can be told apart
    // from a chip at an unexpected address or a dead bus (nothing at all).
    {
        String found;
        for (uint8_t a = 0x08; a < 0x78; a++) {
            Wire.beginTransmission(a);
            if (Wire.endTransmission() == 0) {
                char buf[6];
                snprintf(buf, sizeof buf, " 0x%02X", a);
                found += buf;
            }
        }
        Serial.println("[I2C] devices:" + (found.length() ? found : String(" none")) +
                       "  (expect ADS1115 0x49, MCP4725 0x60)");
    }

    // Analog front-end. Latch the outcome -- a failure here must stay visible
    // for the lifetime of the session, not just scroll past on the console.
    adcReady = adc.begin();
    if (!adcReady) {
        Serial.println("[ERR] ADS1115 init failed");
    }
    dacReady = potentiostat.begin();
    if (!dacReady) {
        Serial.println("[ERR] MCP4725 init failed");
    }
    afeReady = adcReady && dacReady;

    // Alert pin from ADS1115 (input; polling used, but keep configured).
    pinMode(ADS_ALERT_PIN, INPUT);

    // HMI.
    buttons.begin();
    led.begin();

    // Operator display. A dead panel does NOT degrade the device: the handheld
    // still measures and still answers the Pi, which owns the data. So this is
    // reported on the console and nowhere else -- but it is reported with the
    // register values, not as a bare "failed", because the difference between
    // 0xFF (nothing on MISO) and a wrong selfdiag is the difference between
    // chasing a wire and chasing a panel.
    if (display.begin()) {
        Serial.println("[BOOT] TFT verified: " + display.diagnostic());
        display.showBoot();
    } else {
        Serial.println("[WARN] TFT did not verify: " + display.diagnostic());
        Serial.println("[WARN]   all 0x00/0xFF means no answer at all. Check CS"
                       " (GPIO" + String(TFT_CS_PIN) + ") before the panel:"
                       " an unselected controller reads exactly like a dead one.");
        Serial.println("[WARN]   reads also need the SDO/MISO wire on GPIO"
                       + String(TFT_MISO_PIN) + ".");
    }
    display.setAfe(adcReady, dacReady);

    if (afeReady) {
        Serial.println("[BOOT] Ready.");
    } else {
        // Announce degradation unprompted so the Pi knows before its first
        // scan, and blink the LED so the fault is visible on the bench too.
        Serial.println("[BOOT] DEGRADED: " + afeFaultReason());
        uart.sendStatusDegraded(afeFaultReason());
        led.blink();
    }

    // Leave the status screen up: on a handheld in a field this is the only
    // thing that says whether the device is fit to take a reading.
    display.showStatus();
}

void loop() {
    // 1. Poll buttons and forward presses to the Pi.
    //
    // The Pi is the sole owner of the scan trigger: it receives DATA:BUTTON
    // and answers with CMD:SCAN. The ESP32 deliberately does NOT run a local
    // sweep here -- doing both produced two 20 s sweeps per press and let the
    // Pi pair an unsolicited reading with the wrong set of captured images.
    uint8_t btn = buttons.poll();
    if (btn != BTN_NONE) {
        uart.sendButton(btn);
    }

    // 2. Handle any incoming UART command.
    String cmd = uart.readCommand();
    if (cmd.length() > 0) {
        display.notePiMessage();
        dispatch(cmd);
    }

    // 3. Console commands over USB, for bench work.
    //
    // Only one so far: R0..R3 turns the display. Which rotation reads the
    // right way up depends on how the panel is mounted in the shell, and
    // nothing in the firmware can work that out -- so rather than guess and
    // reflash, turn it live, read the number off the footer, and set
    // TFT_ROTATION to whichever one looked right.
    if (Serial.available()) {
        String line = Serial.readStringUntil('\n');
        line.trim();
        line.toUpperCase();
        if (line.length() == 2 && line[0] == 'R' &&
            line[1] >= '0' && line[1] <= '3') {
            const uint8_t r = line[1] - '0';
            display.setRotation(r);
            Serial.println("[TFT] rotation " + String(r) +
                           (display.ready() ? "" : " (panel not verified, "
                                                   "nothing drawn)"));
        } else if (line.length() > 0) {
            Serial.println("[CON] unknown: '" + line + "'. Try R0, R1, R2, R3.");
        }
    }

    // 4. Keep the non-blocking LED blink running.
    led.update();

    // 5. Read the battery on our own schedule.
    //
    // Nothing else does: CMD:BATTERY only arrives when the Pi asks, so a
    // handheld out in a field with the Pi asleep would show "--" for the
    // whole session while the cell quietly ran down. The display is the only
    // battery gauge the device has, so it has to take its own readings.
    static uint32_t lastBattMs = 0;
    if (adcReady && (lastBattMs == 0 || millis() - lastBattMs > 10000)) {
        lastBattMs = millis();
        display.setBattery(adc.readBattery(), true);
    }

    // 6. Repaint whatever went stale -- the Pi-link age and the battery.
    //    Rate-limited and change-gated inside tick(), so this is cheap and
    //    the rows update themselves once the Pi stops answering or the cell
    //    drops, which is the failure an operator needs to see unprompted.
    display.tick();
}
