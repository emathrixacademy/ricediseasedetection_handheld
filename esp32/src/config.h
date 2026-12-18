#ifndef CONFIG_H
#define CONFIG_H

// =============================================================
// Handheld Rice Disease Scanner - Biosensor Controller
// Central pin and constant definitions (ESP32 DevKit / esp32dev)
// =============================================================

// ----- UART2 (link to Raspberry Pi) -----
#define UART2_RX_PIN      16      // RX2
#define UART2_TX_PIN      17      // TX2
// 921600, not 115200: the Pi streams camera frames over this link as JPEG
// (CMD:IMG), and at 115200 a 15 KB frame takes 1.3 s. Must match the Pi's
// UART_BAUD (pi5/config.py).
#define UART2_BAUD        921600
// The RX buffer has to hold what arrives while loop() is busy elsewhere
// (a redraw, a button poll) before an image is read out of it.
#define UART2_RX_BUFFER   8192
// Largest JPEG the ESP32 accepts. The Pi lowers the quality until a frame fits.
#define IMG_MAX_BYTES     40000

// ----- Debug serial (USB) -----
#define DEBUG_BAUD        115200

// ----- I2C bus -----
#define I2C_SDA_PIN       21
#define I2C_SCL_PIN       22
#define I2C_FREQ_HZ       400000

// ----- Buttons (active low) -----
// NOTE: GPIO34 is input-only and has NO internal pull-up.
//       An EXTERNAL pull-up resistor is required for BTN_MENU.
#define BTN_SCAN_PIN      32
#define BTN_MODE_PIN      33
#define BTN_MENU_PIN      34      // input-only, external pull-up needed
#define BTN_ACTIVE_LOW    1

// Button identifiers returned by Buttons::poll()
#define BTN_NONE          0
#define BTN_ID_SCAN       1
#define BTN_ID_MODE       2
#define BTN_ID_MENU       3

#define BTN_DEBOUNCE_MS   40

// ----- Status LED -----
#define LED_PIN           27
#define LED_BLINK_MS      250     // default non-blocking blink interval

// ----- ADS1115 ALERT/RDY -----
#define ADS_ALERT_PIN     35

// ----- 2.4" ILI9341 TFT on VSPI -----
// VSPI is otherwise unused by the potentiostat, so the display costs no
// analog pins. Verified on the bench 2026-12-10: with CS on GPIO5 the
// controller reads back power 0x9C, pixfmt 0x05, selfdiag 0xC0 at 1, 4 and
// 10 MHz alike.
//
// CS on GPIO5 is a strapping pin and must be HIGH at boot. It has an internal
// pull-up and the ILI9341's CS is a high-impedance input, so the panel does
// not pull it down. If the ESP32 stops booting with the panel attached, CS is
// the first thing to suspect.
//
// DC and RESET must NOT sit on GPIO16/17: those are UART2 to the Pi, and the
// display would cost the entire link. They are on 25/26 instead.
//
// TFT_BENCH_WIRING swaps DC/RESET back to 16/17 for a bare ESP32 with no Pi
// attached, which is how this panel was first proven working. Select it with
// the esp32dev_bench environment; never build the handheld with it.
#define TFT_CS_PIN        5
#define TFT_SCK_PIN       18     // VSPI SCK, shared
#define TFT_MOSI_PIN      23     // VSPI MOSI, shared
#define TFT_MISO_PIN      19     // VSPI MISO -- needed to read the panel back
#ifdef TFT_BENCH_WIRING
  #define TFT_DC_PIN      16     // bench only: clashes with UART2 RX
  #define TFT_RST_PIN     17     // bench only: clashes with UART2 TX
#else
  #define TFT_DC_PIN      25
  #define TFT_RST_PIN     26
#endif
#define TFT_SPI_HZ        10000000  // 10 MHz: verified stable on jumper wires
// 240 x 320 PORTRAIT: 240 px across, 320 down. The window cut in the shell is
// taller than it is wide, so the panel is mounted upright; rotation 0 is the
// same portrait upside down, and 1 and 3 are the landscape pair, which put
// every line on its side here. 2 is the one that reads correctly with the
// buttons at the bottom, checked against the assembled device.
//
// Send R0..R3 over USB serial to try the others live rather than rebuilding
// to find out.
#define TFT_ROTATION      2
// The glass on the assembled handheld is 320 x 240 and reads upright in
// rotation 2, so lay out against 320 x 240, not the library's 240 x 320.
// Before this was set, a 240-wide screen left an 80 px strip of noise on
// the right and drew the footer off the bottom edge (2026-12-11).
#define TFT_NATIVE_LANDSCAPE  1
// The handheld's panel takes its colours in R-G-B order, not the B-G-R the
// library assumes; without this red and blue are swapped on every screen and
// in the camera preview. Set to 0 if a replacement panel shows red as blue.
#define TFT_PANEL_RGB         1

// A healthy ILI9341 answers these. selfDiag 0xC0 is the controller's own
// self-test passing; pixelFmt 0x05 is 16 bits per pixel. powerMode is checked
// by its top bit (booster on) rather than an exact match, because the lower
// bits legitimately differ with sleep/partial/normal mode.
#define TFT_EXPECT_SELFDIAG   0xC0
#define TFT_EXPECT_PIXFMT     0x05

// How long the Pi may stay silent before the display calls the link stale.
#define PI_LINK_STALE_MS      5000

// ----- I2C device addresses -----
#define MCP4725_ADDR      0x60
#define ADS1115_ADDR      0x49

// ----- ADS1115 channels -----
#define ADS_CH_WE         0       // AIN0: working electrode current (TIA output)
#define ADS_CH_RE         1       // AIN1: reference electrode voltage
#define ADS_CH_BATT       2       // AIN2: battery voltage (through divider)
#define ADS_CH_VGND       3       // AIN3: measured virtual ground (MCP6004 U1D buffer)

// ----- Analog front-end constants -----
#define VIRTUAL_GND_V     1.65f   // nominal virtual ground; sweeps use the measured AIN3 value
#define TIA_RF_OHM        100000.0f  // transimpedance feedback resistor (100 kOhm)

// Battery voltage divider ratio (pack volts / volts at AIN2). The handheld's
// pack is a 3-cell (3S) Li-ion, ~12.6 V full: with ratio 2.0 the screen showed
// 2.07 V for a ~12.4 V pack, so the divider is 6x larger than first assumed
// (Dec 2026, team measurement). AIN2 then sees at most 12.6 / 12 = 1.05 V.
// Re-check with a multimeter on the pack and correct here if needed.
#define BATT_DIVIDER_RATIO 12.0f
#define BATT_CELLS 3                // cells in series; thresholds below are per cell
#define BATT_CELL_LOW_V 3.40f       // nearly empty
#define BATT_CELL_MID_V 3.60f       // getting low

// MCP4725 DAC characteristics
#define DAC_VREF_MV       3300.0f // DAC reference / supply in millivolts
#define DAC_MAX_COUNTS    4095    // 12-bit

// ----- Differential Pulse Voltammetry (DPV) -----
// Potentials are the WORKING electrode vs the REFERENCE electrode (mV).
// The control amplifier holds V_RE = V_DAC and the TIA holds WE at V_GND, so
// E(WE vs RE) = V_GND - V_DAC and the DAC is commanded to V_GND - E.
// Current is reported anodic-positive (oxidation > 0), in microamps.

// H2O2 (oxidation): anodic sweep, positive pulses (Development Methods, 8.4).
#define DPV_H2O2_START_MV    -200.0f
#define DPV_H2O2_END_MV       600.0f
#define DPV_H2O2_STEP_MV        4.0f
#define DPV_H2O2_PULSE_MV      50.0f

// Nitrate (reduction): cathodic sweep, negative pulses.
// PROVISIONAL: set and confirmed during biosensor integration (methods, 8.4).
// Literature reference (Shariar & Hinoue 2010, Anal. Sci. 26:1173): DPV of nitrate at a
// pretreated COPPER working electrode, Ag/AgCl reference, 0.1 M Na2SO4 at pH 2.0,
// pulse amplitude 50 mV, sampling time 50 ms, scan rate 18 mV/s (ours: 4 mV / 100 ms =
// 40 mV/s). Nitrate reduction normally needs a copper(-modified) working electrode;
// check the electrode before relying on these values.
#define DPV_NO3_START_MV        0.0f
#define DPV_NO3_END_MV       -800.0f
#define DPV_NO3_STEP_MV        -4.0f
#define DPV_NO3_PULSE_MV      -50.0f

// Timing, shared by both analytes.
#define DPV_PULSE_WIDTH_MS   50     // pulse length (ms)
#define DPV_STEP_PERIOD_MS  100     // total time per step (base + pulse)

// Max samples buffered for a DPV sweep (safety cap for raw JSON output)
#define DPV_MAX_POINTS      256

// ----- Reading validity -----
// The TIA output swings about +/-1.6 V around V_GND: +/-16.5 uA at 100 kOhm.
// Beyond this margin the amplifier is at its rail and the current is unknown.
#define TIA_SATURATION_V     1.55f   // |Vout - Vgnd| above this = saturated
// Below this peak-to-peak differential current the curve is flat: the
// electrodes are not in contact (open cell). ADS1115 LSB is 1.25 nA here.
#define DPV_NO_SIGNAL_UA     0.02f

#endif // CONFIG_H
