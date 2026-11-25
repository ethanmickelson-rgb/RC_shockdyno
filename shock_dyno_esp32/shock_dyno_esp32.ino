/*
  shock_dyno_esp32.ino
  RC shock dyno firmware for an ESP32-WROOM-32 dev board (Inland / DOIT DevKit V1).
  Same serial protocol as the Nano version, so dyno.py works with either.

  Build: Arduino IDE, "esp32 by Espressif Systems" board package 3.x,
         board "DOIT ESP32 DEVKIT V1". No extra libraries.

  What it does
    - The LEDC peripheral makes the STEP pulses in hardware (no jitter from code).
    - The PCNT peripheral counts those same pulses in hardware, so the crank
      position never loses a step, even with Bluetooth running.
    - The load cell ADC (HX711 now, ADS1220 later) tells the ESP32 when a
      sample is ready. Every sample is stamped with the step count at that
      instant, so force and position are from the same moment.
    - An optional once-per-rev index sensor catches skipped steps.
    - Data goes to the PC as 12 byte binary packets over USB (or Bluetooth).

  Wiring (3.3 V logic. No ESP32 pin may see 5 V. See the wiring page.)
    Stepper driver (TB6600, PUL- DIR- EN- to GND):
      GPIO25 -> PUL+     GPIO26 -> DIR+     GPIO27 -> EN+ (optional)
    ADC_TYPE 1, HX711 (powered from 3.3 V):  GPIO21 <- DT    GPIO22 -> SCK
    ADC_TYPE 2, ADS1220 (DVDD on 3.3 V):     GPIO21 <- DRDY  GPIO22 -> CS
                                             GPIO18 -> SCLK  GPIO23 -> DIN  GPIO19 <- DOUT
    Optional: GPIO33 <- index sensor, GPIO34 <- thermistor divider (from 3.3 V)

  Serial: 500000 baud. Commands are one line each, end with newline.
    ?        identify and show limits
    G        ADC check (ADS1220: registers, expect 0E C4 C0 00)
    E1 / E0  driver on / off
    H        home: turn slowly until the index sensor fires
    D1 / D0  direction forward / reverse (only when stopped)
    V<x>     target crank speed in rev/s, e.g. V2.5   (V0 = ramp to stop)
    S1 / S0  binary stream on / off
    R        average 128 raw ADC samples: "RAW mean min max"
    C        thermistor reading, scaled 0..1023: "TEMP adc"
    P        status line
    X        stop now and turn the driver off
    K        keep-alive (any byte counts)

  While streaming, the motor stops by itself if the PC is silent for 2 s.
*/

#include <Arduino.h>
#include <SPI.h>
#include "driver/gpio.h"
#include "driver/ledc.h"
#include "driver/pulse_cnt.h"
#include "esp_arduino_version.h"
#include "esp_rom_sys.h"
#include "soc/gpio_periph.h"
#include "soc/io_mux_reg.h"

// ----------------------------- user settings -----------------------------
#define ADC_TYPE        2       // 1 = HX711 (current setup), 2 = ADS1220 (upgrade)
#define HX711_SPS       80      // 80 with the RATE pin mod, 10 on a stock board
#define MICROSTEPS      8       // must match the driver DIP switches (8 = 1600 pulse/rev)
#define FULL_STEPS_REV  200     // 1.8 degree motor
#define MAX_STEP_HZ     20000UL // TB6600 optocouplers are slow
#define USE_INDEX       0       // 1 = index sensor on GPIO33, 0 = no sensor
#define INDEX_EDGE      FALLING // hall modules pull low at the magnet
#define DIR_FWD_LEVEL   HIGH    // flip if the crank turns the wrong way
#define ACCEL_REV_S2    6.0f    // ramp rate, rev/s per second
#define HOME_REV_S      0.5f    // homing speed, rev/s
#define ADC_REG1        0xC4    // ADS1220 only: 0xC4 = 1000 samples/s, 0xA4 = 600
#define ADS1220_SPS     1000    // keep in step with ADC_REG1
#define BAUD            500000UL
#define HOST_TIMEOUT_MS 2000UL
#define USE_BLUETOOTH   0       // 1 = talk over Bluetooth serial instead of USB (untested)
#define BT_NAME         "ShockDyno"
// --------------------------------------------------------------------------

// Pins (GPIO numbers)
#define PIN_STEP   25
#define PIN_DIR    26
#define PIN_EN     27
#define PIN_INDEX  33
#define PIN_THERM  34            // input only pin, ADC1
#define PIN_DRDY   21            // HX711 DT or ADS1220 DRDY
#define PIN_HXSCK  22            // HX711 SCK
#define PIN_CS     22            // ADS1220 CS (same pin, only one ADC is fitted)
#define PIN_SCLK   18
#define PIN_MISO   19
#define PIN_MOSI   23
// The step counter reads the STEP pin back inside the chip. If the firmware
// reports "step counter" errors, set this to a free pin (for example 32) and
// add a jumper wire from GPIO25 to that pin.
#define PIN_STEP_SENSE PIN_STEP

#if !defined(CONFIG_IDF_TARGET_ESP32)
#error "This sketch is for the original ESP32 (ESP32-WROOM-32). Select board DOIT ESP32 DEVKIT V1."
#endif
#if ESP_ARDUINO_VERSION_MAJOR < 3
#error "Needs the esp32 board package version 3.x. Update it in the Boards Manager."
#endif

#define STEPS_PER_REV (FULL_STEPS_REV * MICROSTEPS)
#if (FULL_STEPS_REV * MICROSTEPS) > 32000
#error "Too many microsteps for the 16 bit step counter."
#endif
#if ADC_TYPE == 1
#define ADC_SPS HX711_SPS
#define ADC_NAME "hx711"
#else
#define ADC_SPS ADS1220_SPS
#define ADC_NAME "ads1220"
#endif

#if USE_BLUETOOTH
#include <BluetoothSerial.h>
BluetoothSerial SerialBT;
#define IO SerialBT
#else
#define IO Serial
#endif

// Step pulses: LEDC high speed timer 0, 10 bit, 80 MHz clock, 50 % duty.
// Frequency changes take effect at the start of the next pulse, so no pulse
// is ever cut short.
#define STEP_MODE   LEDC_HIGH_SPEED_MODE
#define STEP_TIMER  LEDC_TIMER_0
#define STEP_CHAN   LEDC_CHANNEL_0
#define STEP_DUTY   512
#define MIN_STEP_HZ 100UL
#define MAX_REV_S ((float)MAX_STEP_HZ / STEPS_PER_REV)
#define MIN_REV_S ((float)MIN_STEP_HZ / STEPS_PER_REV)

// Packet flags
#define FL_HOMED    0x01
#define FL_NOINDEX  0x02   // moving but the index sensor stopped firing
#define FL_DROPPED  0x04   // a sample was lost
#define FL_HOSTLOST 0x08   // watchdog stopped the motor
#define FL_ATSPEED  0x10   // ramp finished, speed is steady
#define FL_REVERSE  0x20
#define FL_COUNTERR 0x40   // step counter disagrees with the commanded speed

// ADS1220 commands
#define ADS_RESET 0x06
#define ADS_START 0x08
#define ADS_RREG  0x20
#define ADS_WREG  0x40

struct Sample {
  uint16_t t;       // micros()/4, wraps every 262 ms
  uint16_t pos;     // crank step count, 0..STEPS_PER_REV-1
  uint8_t  adc[3];  // 24 bit two's complement, MSB first
  int8_t   idxErr;  // step count at last index pulse (should stay near 0)
  uint8_t  flags;
};

portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
pcnt_unit_handle_t    pcntUnit = NULL;
pcnt_channel_handle_t pcntChan = NULL;
QueueHandle_t sampQueue = NULL;
TaskHandle_t  sampTaskHandle = NULL;
SPISettings   adsSpi(2000000, MSBFIRST, SPI_MODE1);

volatile int      posOffset = 0;      // counter reading (0..STEPS_PER_REV-1) that means "position 0"
volatile uint32_t stepsSinceIdx = 0;
volatile uint16_t revCount = 0;
volatile int8_t   idxErr = 0;
volatile uint8_t  flags = 0;
volatile bool     homing = false;
volatile bool     reverse = false;
volatile bool     sampBusy = false;   // a sample is latched and being read
volatile bool     sampPause = false;
volatile uint16_t latchT = 0, latchPos = 0;
volatile int8_t   latchIe = 0;
volatile uint8_t  latchFl = 0;

bool  streaming = false;
bool  driverOn = false;
bool  running = false;                // step pulses are on
bool  stepHwOk = false;
float curRevS = 0.0f;
float targetRevS = 0.0f;
unsigned long lastRamp = 0;
unsigned long lastRx = 0;
int lastPollRaw = 0;
float chkExpected = 0.0f;
uint32_t chkCounted = 0;
uint8_t seq = 0;
bool adcOk = false;

// raw averaging for the R command
uint8_t rawLeft = 0;
int32_t rawSum = 0, rawMin = 0, rawMax = 0;

char line[20];
uint8_t lineLen = 0;

void drainSamples();
void rampTask();

// ------------------------------ step counter ------------------------------

// Hardware counter reading folded into 0..STEPS_PER_REV-1. The counter
// resets itself at +/- one rev, so this is always exact.
static inline int ARDUINO_ISR_ATTR rawMod() {
  int c = 0;
  pcnt_unit_get_count(pcntUnit, &c);
  c %= STEPS_PER_REV;
  if (c < 0) c += STEPS_PER_REV;
  return c;
}

// Crank position in steps, 0..STEPS_PER_REV-1.
static inline uint16_t ARDUINO_ISR_ATTR readPos() {
  int p = rawMod() - posOffset;
  if (p < 0) p += STEPS_PER_REV;
  return (uint16_t)p;
}

bool stepHardwareInit() {
  // 1. Counter first. This sets the pin up as an input.
  pcnt_unit_config_t ucfg = {};
  ucfg.low_limit = -STEPS_PER_REV;
  ucfg.high_limit = STEPS_PER_REV;
  if (pcnt_new_unit(&ucfg, &pcntUnit) != ESP_OK) return false;
  pcnt_glitch_filter_config_t fcfg = {};
  fcfg.max_glitch_ns = 1000;                                 // ignore spikes under 1 us
  pcnt_unit_set_glitch_filter(pcntUnit, &fcfg);
  pcnt_chan_config_t ccfg = {};
  ccfg.edge_gpio_num = PIN_STEP_SENSE;
  ccfg.level_gpio_num = -1;
  if (pcnt_new_channel(pcntUnit, &ccfg, &pcntChan) != ESP_OK) return false;
  pcnt_channel_set_edge_action(pcntChan, PCNT_CHANNEL_EDGE_ACTION_INCREASE, PCNT_CHANNEL_EDGE_ACTION_HOLD);
  pcnt_channel_set_level_action(pcntChan, PCNT_CHANNEL_LEVEL_ACTION_KEEP, PCNT_CHANNEL_LEVEL_ACTION_KEEP);
  // Watch points switch on the hardware reset-to-zero at each limit.
  pcnt_unit_add_watch_point(pcntUnit, STEPS_PER_REV);
  pcnt_unit_add_watch_point(pcntUnit, -STEPS_PER_REV);
  if (pcnt_unit_enable(pcntUnit) != ESP_OK) return false;
  pcnt_unit_clear_count(pcntUnit);
  if (pcnt_unit_start(pcntUnit) != ESP_OK) return false;

  // 2. Pulse generator. Duty 0 = no pulses yet.
  ledc_timer_config_t tc = {};
  tc.speed_mode = STEP_MODE;
  tc.duty_resolution = LEDC_TIMER_10_BIT;
  tc.timer_num = STEP_TIMER;
  tc.freq_hz = 1000;
  tc.clk_cfg = LEDC_USE_APB_CLK;
  if (ledc_timer_config(&tc) != ESP_OK) return false;
  ledc_channel_config_t cc = {};
  cc.gpio_num = PIN_STEP;
  cc.speed_mode = STEP_MODE;
  cc.channel = STEP_CHAN;
  cc.intr_type = LEDC_INTR_DISABLE;
  cc.timer_sel = STEP_TIMER;
  cc.duty = 0;
  cc.hpoint = 0;
  if (ledc_channel_config(&cc) != ESP_OK) return false;

  // 3. The pulse generator made the pin output-only. Turn its input buffer
  //    back on so the counter can see the pulses.
  PIN_INPUT_ENABLE(GPIO_PIN_MUX_REG[PIN_STEP_SENSE]);

  // Strongest pin drive: the TB6600 inputs are optocoupler LEDs.
  gpio_set_drive_capability((gpio_num_t)PIN_STEP, GPIO_DRIVE_CAP_3);
  gpio_set_drive_capability((gpio_num_t)PIN_DIR, GPIO_DRIVE_CAP_3);
  gpio_set_drive_capability((gpio_num_t)PIN_EN, GPIO_DRIVE_CAP_3);
  return true;
}

void setFlag(uint8_t f, bool on) {
  portENTER_CRITICAL(&mux);
  if (on) flags |= f; else flags &= ~f;
  portEXIT_CRITICAL(&mux);
}

// ------------------------------- interrupts -------------------------------

// Index sensor edge. Forward only: in reverse the sensor edge sits at a
// different angle, so it is ignored.
void ARDUINO_ISR_ATTR onIndex() {
  if (reverse) return;
  if (homing) {
    posOffset = rawMod();
    idxErr = 0;
    stepsSinceIdx = 0;
    homing = false;
    portENTER_CRITICAL_ISR(&mux);
    flags |= FL_HOMED;
    flags &= ~FL_NOINDEX;
    portEXIT_CRITICAL_ISR(&mux);
    return;
  }
  if (stepsSinceIdx < (uint32_t)(STEPS_PER_REV / 2)) return;   // bounce or noise
  int e = (int)readPos();
  if (e > STEPS_PER_REV / 2) e -= STEPS_PER_REV;
  if (e > 127) e = 127;
  if (e < -127) e = -127;
  idxErr = (int8_t)e;
  stepsSinceIdx = 0;
  revCount = revCount + 1;
}

// The ADC has a new sample (HX711: DT falls, ADS1220: DRDY falls). Latch
// position and time here, then wake the sampling task to fetch the bits.
void ARDUINO_ISR_ATTR onDrdy() {
  if (sampPause) return;
  if (sampBusy) {
#if ADC_TYPE == 2
    portENTER_CRITICAL_ISR(&mux);
    flags |= FL_DROPPED;                     // previous sample was still being read
    portEXIT_CRITICAL_ISR(&mux);
#endif
    return;                                  // HX711: DT toggles during our own read
  }
  sampBusy = true;
  latchT = (uint16_t)(micros() >> 2);
  latchPos = readPos();
  latchIe = idxErr;
  latchFl = flags;
  BaseType_t woke = pdFALSE;
  vTaskNotifyGiveFromISR(sampTaskHandle, &woke);
  if (woke) portYIELD_FROM_ISR();
}

// ----------------------------------- ADC -----------------------------------

void adcRead(uint8_t *b) {
#if ADC_TYPE == 1
  // HX711: 24 data bits, MSB first, then a 25th pulse = channel A, gain 128.
  // Interrupts are off for the whole read (about 60 us) so the clock can
  // never sit high for the 60 us that would put the chip to sleep.
  uint32_t v = 0;
  portENTER_CRITICAL(&mux);
  for (uint8_t i = 0; i < 24; i++) {
    gpio_set_level((gpio_num_t)PIN_HXSCK, 1);
    esp_rom_delay_us(1);
    v = (v << 1) | (uint32_t)gpio_get_level((gpio_num_t)PIN_DRDY);
    gpio_set_level((gpio_num_t)PIN_HXSCK, 0);
    esp_rom_delay_us(1);
  }
  gpio_set_level((gpio_num_t)PIN_HXSCK, 1);
  esp_rom_delay_us(1);
  gpio_set_level((gpio_num_t)PIN_HXSCK, 0);
  portEXIT_CRITICAL(&mux);
  b[0] = (uint8_t)(v >> 16);
  b[1] = (uint8_t)(v >> 8);
  b[2] = (uint8_t)v;
#else
  SPI.beginTransaction(adsSpi);
  digitalWrite(PIN_CS, LOW);
  b[0] = SPI.transfer(0);
  b[1] = SPI.transfer(0);
  b[2] = SPI.transfer(0);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
#endif
}

void sampleTask(void *) {
  for (;;) {
    if (ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(20)) == 0) {
      // No edge for 20 ms. If a sample is sitting there unread (its edge came
      // before we were listening), read and discard it to restart the cycle.
      bool take = false;
      portENTER_CRITICAL(&mux);
      if (!sampPause && !sampBusy && gpio_get_level((gpio_num_t)PIN_DRDY) == 0) {
        sampBusy = true;
        take = true;
      }
      portEXIT_CRITICAL(&mux);
      if (take) {
        uint8_t junk[3];
        adcRead(junk);
        sampBusy = false;
      }
      continue;
    }
    Sample s;
    adcRead(s.adc);
    s.t = latchT;
    s.pos = latchPos;
    s.idxErr = latchIe;
    s.flags = latchFl;
    if (xQueueSend(sampQueue, &s, 0) != pdTRUE) setFlag(FL_DROPPED, true);
    sampBusy = false;
  }
}

#if ADC_TYPE == 2
void adsCommand(uint8_t c) {
  SPI.beginTransaction(adsSpi);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(c);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

void adsReadRegs(uint8_t *rb) {
  SPI.beginTransaction(adsSpi);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(ADS_RREG | 0x03);             // read 4 registers from reg 0
  for (uint8_t i = 0; i < 4; i++) rb[i] = SPI.transfer(0xFF);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

bool adsInit() {
  // reg0 0x0E: AIN0 - AIN1, gain 128, PGA on
  // reg1 ADC_REG1: data rate, normal mode, continuous conversion
  // reg2 0xC0: reference = analog supply (ratiometric with the bridge)
  // reg3 0x00: DRDY on its own pin
  const uint8_t cfg[4] = {0x0E, ADC_REG1, 0xC0, 0x00};
  adsCommand(ADS_RESET);
  delay(2);
  SPI.beginTransaction(adsSpi);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(ADS_WREG | 0x03);             // write 4 registers from reg 0
  for (uint8_t i = 0; i < 4; i++) SPI.transfer(cfg[i]);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
  delayMicroseconds(50);
  uint8_t rb[4];
  adsReadRegs(rb);
  for (uint8_t i = 0; i < 4; i++) if (rb[i] != cfg[i]) return false;
  adsCommand(ADS_START);
  return true;
}
#endif

// ---------------------------------- motor ----------------------------------

void driverEnable(bool on) {
  digitalWrite(PIN_EN, on ? LOW : HIGH);
  driverOn = on;
}

void pulsesOff() {
  ledc_set_duty(STEP_MODE, STEP_CHAN, 0);    // takes effect after the current pulse
  ledc_update_duty(STEP_MODE, STEP_CHAN);
  running = false;
}

void applySpeed(float revS) {
  if (revS <= 0.0f) {
    if (running) pulsesOff();
    return;
  }
  float hz = revS * STEPS_PER_REV;
  if (hz < (float)MIN_STEP_HZ) hz = (float)MIN_STEP_HZ;
  if (hz > (float)MAX_STEP_HZ) hz = (float)MAX_STEP_HZ;
  ledc_set_freq(STEP_MODE, STEP_TIMER, (uint32_t)(hz + 0.5f));
  if (!running) {
    ledc_set_duty(STEP_MODE, STEP_CHAN, STEP_DUTY);
    ledc_update_duty(STEP_MODE, STEP_CHAN);
    running = true;
  }
}

void rampTask() {
  unsigned long now = millis();
  if (now - lastRamp < 2) return;
  float dt = (now - lastRamp) * 0.001f;
  lastRamp = now;

  // Steps the hardware counter saw since the last call.
  int r = rawMod();
  int d = r - lastPollRaw;
  if (reverse) d = -d;
  if (d < 0) d += STEPS_PER_REV;
  lastPollRaw = r;
  portENTER_CRITICAL(&mux);
  if (stepsSinceIdx < 0x7FFFFFFFUL) stepsSinceIdx += (uint32_t)d;
  portEXIT_CRITICAL(&mux);

  // Self check: counted steps must match the speed that was commanded. This
  // catches a step counter that is not seeing the STEP pin.
  if (running && dt < 0.02f) {
    chkExpected += curRevS * STEPS_PER_REV * dt;
    chkCounted += (uint32_t)d;
    if (chkExpected > 600.0f) {
      if ((float)chkCounted < 0.6f * chkExpected || (float)chkCounted > 1.4f * chkExpected) {
        setFlag(FL_COUNTERR, true);
      }
      chkExpected = 0.0f;
      chkCounted = 0;
    }
  } else {
    chkExpected = 0.0f;
    chkCounted = 0;
  }

  if (curRevS != targetRevS) {
    float stepv = ACCEL_REV_S2 * dt;
    if (curRevS < targetRevS) {
      if (curRevS < MIN_REV_S) curRevS = MIN_REV_S;
      else curRevS += stepv;
      if (curRevS > targetRevS) curRevS = targetRevS;
    } else {
      curRevS -= stepv;
      if (curRevS < targetRevS) curRevS = targetRevS;
      if (targetRevS <= 0.0f && curRevS < MIN_REV_S) curRevS = 0.0f;
    }
    applySpeed(curRevS);
  }
  setFlag(FL_ATSPEED, running && curRevS == targetRevS);

#if USE_INDEX
  // Moving forward, homed, and more than 1.25 rev without an index pulse.
  if (running && !reverse && !homing && (flags & FL_HOMED) &&
      stepsSinceIdx > (uint32_t)(STEPS_PER_REV + STEPS_PER_REV / 4)) {
    setFlag(FL_NOINDEX, true);
  }
#endif
}

void stopNow() {
  pulsesOff();
  curRevS = 0.0f;
  targetRevS = 0.0f;
  homing = false;
  driverEnable(false);
  setFlag(FL_HOMED, false);                  // position is lost once the driver is off
}

// -------------------------------- commands --------------------------------

void reply(const char *s) {
  if (!streaming) IO.println(s);
}

void doHome() {
#if USE_INDEX
  if (reverse) { reply("ERR home needs forward direction (D1)"); return; }
  driverEnable(true);
  setFlag(FL_HOMED, false);
  homing = true;
  targetRevS = HOME_REV_S;
  unsigned long t0 = millis();
  unsigned long limit = (unsigned long)(3000.0f / HOME_REV_S) + 2000UL;  // about 3 revs
  while (homing && millis() - t0 < limit) {
    rampTask();
    drainSamples();
    while (IO.available()) { IO.read(); lastRx = millis(); }
    delay(1);
  }
  targetRevS = 0.0f;
  if (homing) {
    homing = false;
    reply("ERR no index pulse. Check the sensor on GPIO33.");
  } else {
    reply("HOMED");
  }
#else
  // No sensor: position 0 is wherever the crank is now. dyno.py then finds
  // full extension by itself.
  driverEnable(true);
  posOffset = rawMod();
  idxErr = 0;
  stepsSinceIdx = 0;
  setFlag(FL_HOMED, true);
  reply("HOMED MANUAL");
#endif
}

void handleLine() {
  line[lineLen] = 0;
  char c = line[0];
  switch (c) {
    case '?':
      if (!streaming) {
        IO.print("DYNO2 spr="); IO.print(STEPS_PER_REV);
        IO.print(" idx="); IO.print(USE_INDEX);
        IO.print(" sps="); IO.print(ADC_SPS);
        IO.print(" maxrps="); IO.print(MAX_REV_S, 3);
        IO.print(" minrps="); IO.print(MIN_REV_S, 4);
        IO.print(" adc="); IO.print(adcOk ? 1 : 0);
        IO.print(" type="); IO.print(ADC_NAME);
        IO.print(" mcu=esp32 step="); IO.println(stepHwOk ? 1 : 0);
      }
      break;
    case 'G':
      if (!streaming) {
#if ADC_TYPE == 2
        sampPause = true;                     // keep data reads out of the way
        delay(3);
        uint8_t rb[4];
        adsReadRegs(rb);
        sampPause = false;
        IO.print("REG");
        for (uint8_t i = 0; i < 4; i++) {
          IO.print(' ');
          if (rb[i] < 16) IO.print('0');
          IO.print(rb[i], HEX);
        }
        IO.println();
#else
        IO.println("REG HX711 (no registers to read)");
#endif
      }
      break;
    case 'E':
      if (line[1] == '1') driverEnable(true);
      else stopNow();
      reply("OK");
      break;
    case 'H':
      doHome();
      break;
    case 'D':
      if (running) { reply("ERR stop first"); break; }
      reverse = (line[1] == '0');
      digitalWrite(PIN_DIR, reverse ? !DIR_FWD_LEVEL : DIR_FWD_LEVEL);
      pcnt_channel_set_edge_action(pcntChan,
          reverse ? PCNT_CHANNEL_EDGE_ACTION_DECREASE : PCNT_CHANNEL_EDGE_ACTION_INCREASE,
          PCNT_CHANNEL_EDGE_ACTION_HOLD);
      setFlag(FL_REVERSE, reverse);
      reply("OK");
      break;
    case 'V': {
      float v = atof(line + 1);
      if (v < 0.0f) v = 0.0f;
      if (v > 0.0f && v < MIN_REV_S) v = MIN_REV_S;
      if (v > MAX_REV_S) v = MAX_REV_S;
      if (v > 0.0f && !driverOn) driverEnable(true);
      targetRevS = v;
      reply("OK");
      break;
    }
    case 'S':
      if (line[1] == '1') {
        setFlag(FL_DROPPED | FL_HOSTLOST | FL_COUNTERR, false);
        lastRx = millis();
        streaming = true;
      } else {
        streaming = false;
        IO.flush();
        IO.println("OK");
      }
      break;
    case 'R':
      if (!streaming) { rawSum = 0; rawLeft = 128; }
      break;
    case 'C':
      if (!streaming) {
        // Report as a 0..1023 fraction of the 3.3 V supply, like the Nano does.
        long mv = (long)analogReadMilliVolts(PIN_THERM);
        long v = mv * 1023L / 3300L;
        if (v > 1023) v = 1023;
        IO.print("TEMP "); IO.println(v);
      }
      break;
    case 'P':
      if (!streaming) {
        IO.print("STAT pos="); IO.print(readPos());
        IO.print(" rev="); IO.print((unsigned)revCount);
        IO.print(" idxerr="); IO.print((int)idxErr);
        IO.print(" flags="); IO.print((unsigned)flags, HEX);
        IO.print(" rps="); IO.println(curRevS, 3);
      }
      break;
    case 'X':
      stopNow();
      reply("OK");
      break;
    default:
      break;                                  // K and anything else: keep-alive only
  }
}

void serialTask() {
  while (IO.available()) {
    char c = (char)IO.read();
    lastRx = millis();
    if (c == '\n' || c == '\r') {
      if (lineLen > 0) handleLine();
      lineLen = 0;
    } else if (lineLen < sizeof(line) - 1) {
      line[lineLen++] = c;
    }
  }
  if (streaming && targetRevS > 0.0f && millis() - lastRx > HOST_TIMEOUT_MS) {
    targetRevS = 0.0f;                        // PC went quiet: ramp down
    setFlag(FL_HOSTLOST, true);
  }
}

// Move samples from the sampling task to the PC (or to the R average).
void drainSamples() {
  static uint8_t out[240];                    // up to 20 packets per write
  size_t n = 0;
  Sample s;
  while (xQueueReceive(sampQueue, &s, 0) == pdTRUE) {
    if (streaming) {
      uint8_t *pk = out + n;
      pk[0] = 0xA5;
      pk[1] = seq++;
      pk[2] = (uint8_t)(s.t & 0xFF);
      pk[3] = (uint8_t)(s.t >> 8);
      pk[4] = (uint8_t)(s.pos & 0xFF);
      pk[5] = (uint8_t)(s.pos >> 8);
      pk[6] = s.adc[0];
      pk[7] = s.adc[1];
      pk[8] = s.adc[2];
      pk[9] = (uint8_t)s.idxErr;
      pk[10] = s.flags;
      uint8_t x = 0;
      for (uint8_t k = 1; k < 11; k++) x ^= pk[k];
      pk[11] = x;
      n += 12;
      if (n + 12 > sizeof(out)) { IO.write(out, n); n = 0; }
    } else if (rawLeft) {
      int32_t v = ((int32_t)s.adc[0] << 16) | ((int32_t)s.adc[1] << 8) | s.adc[2];
      if (v & 0x800000L) v -= 0x1000000L;
      if (rawLeft == 128) { rawMin = v; rawMax = v; }
      if (v < rawMin) rawMin = v;
      if (v > rawMax) rawMax = v;
      rawSum += v;                            // 128 * 2^23 fits in 32 bits
      if (--rawLeft == 0) {
        IO.print("RAW "); IO.print(rawSum / 128);
        IO.print(' '); IO.print(rawMin);
        IO.print(' '); IO.println(rawMax);
      }
    }
  }
  if (n) IO.write(out, n);
}

// ---------------------------------- setup ----------------------------------

void setup() {
  pinMode(PIN_EN, OUTPUT);
  digitalWrite(PIN_EN, HIGH);                 // driver off at power-up
  pinMode(PIN_DIR, OUTPUT);
  digitalWrite(PIN_DIR, DIR_FWD_LEVEL);
  pinMode(PIN_DRDY, INPUT_PULLUP);
  pinMode(PIN_INDEX, INPUT_PULLUP);

#if USE_BLUETOOTH
  Serial.begin(115200);
  SerialBT.begin(BT_NAME);
  Serial.println("Bluetooth serial started as " BT_NAME);
#else
  Serial.setTxBufferSize(2048);
  Serial.begin(BAUD);
#endif

  stepHwOk = stepHardwareInit();
  if (!stepHwOk) setFlag(FL_COUNTERR, true);

#if ADC_TYPE == 1
  pinMode(PIN_HXSCK, OUTPUT);
  digitalWrite(PIN_HXSCK, LOW);               // low = HX711 awake
  adcOk = false;
  for (uint16_t i = 0; i < 1500 && !adcOk; i++) {   // DT goes low when a sample is ready
    if (digitalRead(PIN_DRDY) == LOW) adcOk = true;
    delay(1);
  }
#else
  pinMode(PIN_CS, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  SPI.begin(PIN_SCLK, PIN_MISO, PIN_MOSI, -1);
  delay(50);
  adcOk = adsInit();
#endif

  sampQueue = xQueueCreate(64, sizeof(Sample));
  xTaskCreatePinnedToCore(sampleTask, "sample", 4096, NULL, 20, &sampTaskHandle, ARDUINO_RUNNING_CORE);
  attachInterrupt(digitalPinToInterrupt(PIN_DRDY), onDrdy, FALLING);
#if USE_INDEX
  attachInterrupt(digitalPinToInterrupt(PIN_INDEX), onIndex, INDEX_EDGE);
#endif

  if (!stepHwOk) IO.println("DYNO2 ERR step counter setup failed.");
  else IO.println(adcOk ? "DYNO2 ready" : "DYNO2 ERR ADC not answering. Check its wiring.");
  lastPollRaw = rawMod();
  lastRamp = millis();
  lastRx = millis();
}

void loop() {
  serialTask();
  rampTask();
  drainSamples();
  delay(1);                                   // let other tasks run; samples wait in the queue
}
