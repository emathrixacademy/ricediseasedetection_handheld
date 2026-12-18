#include "adc_reader.h"
#include "config.h"

ADCReader::ADCReader() : _ready(false), _vgnd(VIRTUAL_GND_V) {}

bool ADCReader::begin() {
    // ADS1115 gain: +/-4.096V full scale gives good headroom around 3.3V rails.
    _ads.setGain(GAIN_ONE); // 1x -> +/-4.096V
    _ads.setDataRate(RATE_ADS1115_250SPS);
    _ready = _ads.begin(ADS1115_ADDR);
    // The address is set by where the ADDR pin is wired (GND 0x48, VDD 0x49,
    // SDA 0x4A, SCL 0x4B). A board built with ADDR elsewhere is still the
    // same chip, so try the other three before calling it missing, and say
    // which one answered so the wiring docs can be checked against it.
    if (!_ready) {
        for (uint8_t a = 0x48; a <= 0x4B && !_ready; a++) {
            if (a == ADS1115_ADDR) continue;
            if (_ads.begin(a)) {
                _ready = true;
                Serial.printf("[ADC] ADS1115 answered at 0x%02X, not 0x%02X: "
                              "its ADDR pin is not wired as documented\n",
                              a, ADS1115_ADDR);
            }
        }
    }
    if (_ready) {
        updateVgnd();
    }
    return _ready;
}

float ADCReader::readChannelVolts(uint8_t channel) {
    if (!_ready) return 0.0f;
    int16_t raw = _ads.readADC_SingleEnded(channel);
    return _ads.computeVolts(raw);
}

float ADCReader::updateVgnd() {
    // The 3.3 V rail is not calibrated, so the real mid-rail can sit tens of
    // mV off 1.65 V. Average a few readings of the buffered divider.
    float sum = 0.0f;
    for (int i = 0; i < 8; i++) {
        sum += readChannelVolts(ADS_CH_VGND);
    }
    float v = sum / 8.0f;
    // Implausible (buffer not fitted): keep the nominal value.
    _vgnd = (v > 1.2f && v < 2.1f) ? v : VIRTUAL_GND_V;
    return _vgnd;
}

float ADCReader::readTIAVolts() {
    return readChannelVolts(ADS_CH_WE);
}

float ADCReader::readWE() {
    // Anodic current leaves the TIA node into WE and is supplied through Rf
    // from the output: I = (Vout - Vgnd) / Rf. Convert amps to microamps.
    float amps = (readTIAVolts() - _vgnd) / TIA_RF_OHM;
    return amps * 1.0e6f;
}

float ADCReader::readRE() {
    return readChannelVolts(ADS_CH_RE);
}

float ADCReader::readBattery() {
    // Average 8 conversions: the pack voltage dips with the Pi's load
    // spikes, and one reading would make the screen jump around.
    float sum = 0.0f;
    for (int i = 0; i < 8; i++) {
        sum += readChannelVolts(ADS_CH_BATT);
    }
    return (sum / 8.0f) * BATT_DIVIDER_RATIO;
}
