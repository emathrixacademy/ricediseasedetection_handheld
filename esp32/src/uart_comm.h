#ifndef UART_COMM_H
#define UART_COMM_H

#include <Arduino.h>

// UartComm handles the text-based, newline-terminated protocol between the
// Raspberry Pi and the ESP32 over Serial2.
//
// Pi -> ESP32 commands:
//   CMD:SCAN (= CMD:SCAN:H2O2), CMD:SCAN:NO3, CMD:LED:ON, CMD:LED:OFF, CMD:LED:BLINK, CMD:BATTERY, CMD:STATUS
//
// Pi -> ESP32 screens (the TFT is on the ESP32; the Pi decides what it shows).
// Fields are separated by '|'; text is plain ASCII with no '|' or newline.
// No reply unless the line is malformed (ERR:BAD_SHOW).
//   CMD:SHOW:STATUS:<title>|<key>=<value>|...
//   CMD:SHOW:RESULT:<label>|<percent 0-100>|<tone G|Y|R|N>|<sim 0|1>|<key>=<value>|...
//   CMD:SHOW:ADVICE:<title>|<tone>|<reviewed 0|1>|<sim 0|1>|<action>|<action>|...
//   CMD:SHOW:WARNING:<title>|<message>
//   CMD:SHOW:HOME            (back to the ESP32's own status screen)
//
// Pi -> ESP32 camera frame (binary payload follows the line):
//   CMD:IMG:<len>:<caption>\n<len bytes of baseline JPEG>
//       The image is drawn at the top-left. The caption, if any, goes in a
//       strip under it. Replies ACK:IMG once it is on the glass, or
//       ERR:IMG_SIZE / ERR:IMG_TIMEOUT / ERR:IMG_DECODE. The Pi waits for
//       the reply before sending the next frame, which is the flow control.
//
// ESP32 -> Pi responses:
//   DATA:BIOSENSOR:<analyte>:<status>:<peak_current_ua>,<peak_voltage_v>,<re_voltage_v>,<raw_json>
//       analyte H2O2 | NO3, status OK | SATURATED | NO_SIGNAL
//   DATA:BATTERY:<voltage_v>
//   DATA:BUTTON:<1|2|3>
//   DATA:STATUS:OK                    (only when every subsystem initialised)
//   DATA:STATUS:DEGRADED:<reason>     (a subsystem failed to initialise)
//   ACK:IMG                           (a CMD:IMG frame is on the glass)
//   ERR:<msg>
class UartComm {
public:
    UartComm();

    // Start Serial2 with the configured pins and baud.
    void begin();

    // Return a complete command line (without newline) or "" if none ready.
    String readCommand();

    // Read exactly n raw bytes (an image payload). Gives up when nothing
    // arrives for timeoutMs. dst == nullptr reads and discards.
    bool readExact(uint8_t* dst, size_t n, uint32_t timeoutMs);
    void sendImageAck();

    // Response senders.
    void sendBiosensor(const char* analyte, const char* status,
                       float peakCurrentUA, float peakVoltageV,
                       float reVoltageV, const String& rawJson);
    void sendBattery(float voltageV);
    void sendButton(uint8_t id);
    void sendStatusOk();
    void sendStatusDegraded(const String& reason);
    void sendError(const String& msg);

private:
    String _rxBuffer;
};

#endif // UART_COMM_H
