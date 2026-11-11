/*
  shock_dyno_v2.ino
  RC shock dyno firmware for Arduino Nano (ATmega328P, 16 MHz).

  What it does
    - Timer1 makes the STEP pulses in hardware (no jitter from code).
    - The load cell ADC (HX711 now, ADS1220 later) tells the Nano when a
      sample is ready. Every sample is stamped with the crank step count
      at that instant, so force and position are from the same moment.
    - An optional once-per-rev index sensor catches skipped steps.
    - Data goes to the PC as 12 byte binary packets. dyno.py reads them.

  Wiring (see the wiring diagram page for the full picture)
    Stepper driver (TB6600, PUL- and DIR- to GND):
      D10 -> PUL+ (Timer1 OC1B)   D5 -> DIR+   D6 -> ENA+ (optional)
    ADC_TYPE 1, HX711:    D2 <- DT     D4 -> SCK
    ADC_TYPE 2, ADS1220:  D2 <- DRDY   D7 -> CS   D11 -> DIN   D12 <- DOUT   D13 -> SCLK
    Optional: D3 <- index sensor, A0 <- thermistor divider

  Serial: 500000 baud. Commands are one line each, end with newline.
    ?        identify and show limits
    G        ADC check (ADS1220: registers, expect 0E C4 C0 00)
    E1 / E0  driver on / off
    H        home: turn slowly until the index sensor fires
    D1 / D0  direction forward / reverse (only when stopped)
    V<x>     target crank speed in rev/s, e.g. V2.5   (V0 = ramp to stop)
    S1 / S0  binary stream on / off
    R        average 128 raw ADC samples: "RAW mean min max"
    C        thermistor reading on A0: "TEMP adc"
    P        status line
    X        stop now and turn the driver off
    K        keep-alive (any byte counts)

  While streaming, the motor stops by itself if the PC is silent for 2 s.
*/

#include <SPI.h>
#include <util/atomic.h>

// ----------------------------- user settings -----------------------------
#define ADC_TYPE        1       // 1 = HX711 (current setup), 2 = ADS1220 (upgrade)
#define HX711_SPS       80      // 80 with the RATE pin mod, 10 on a stock board
#define MICROSTEPS      8       // must match the driver DIP switches (8 = 1600 pulse/rev)
#define FULL_STEPS_REV  200     // 1.8 degree motor
#define MAX_STEP_HZ     20000UL // TB6600 optocouplers are slow; StepStick drivers take 25000
#define STEP_PULSE_TICKS 0      // 0 = 50 % duty (TB6600). 64 = 4 us pulse (StepStick drivers)
#define USE_INDEX       0       // 1 = index sensor on D3, 0 = no sensor
#define INDEX_EDGE      FALLING // hall modules pull low at the magnet
#define DIR_FWD_LEVEL   HIGH    // flip if the crank turns the wrong way
#define ACCEL_REV_S2    6.0f    // ramp rate, rev/s per second
#define HOME_REV_S      0.5f    // homing speed, rev/s
#define ADC_REG1        0xC4    // ADS1220 only: 0xC4 = 1000 samples/s, 0xA4 = 600
#define ADS1220_SPS     1000    // keep in step with ADC_REG1
#define BAUD            500000UL
#define HOST_TIMEOUT_MS 2000UL
// --------------------------------------------------------------------------

#define STEPS_PER_REV ((uint16_t)(FULL_STEPS_REV * MICROSTEPS))
#if ADC_TYPE == 1
#define ADC_SPS HX711_SPS
#define ADC_NAME "hx711"
#else
#define ADC_SPS ADS1220_SPS
#define ADC_NAME "ads1220"
#endif

// Pins
#define PIN_DRDY  2
#define PIN_INDEX 3
#define PIN_DIR   5
#define PIN_EN    6
#define PIN_CS    7                  // ADS1220 chip select
#define PIN_HXSCK 4                  // HX711 clock
#define PIN_STEP  10
#define CS_LOW()  (PORTD &= ~_BV(7))
#define CS_HIGH() (PORTD |= _BV(7))
#define HX_SCK_HIGH() (PORTD |= _BV(4))
#define HX_SCK_LOW()  (PORTD &= ~_BV(4))
#define HX_HOLD()     __asm__ __volatile__("nop\n nop\n nop\n nop\n")

// Step timing. Timer1 runs at 16 MHz, one step per timer period.
#define MIN_TOP ((uint16_t)(F_CPU / MAX_STEP_HZ - 1))   // fastest allowed step period
#define MAX_TOP 65535           // 244 steps/s floor
#define MAX_REV_S ((float)F_CPU / (MIN_TOP + 1) / STEPS_PER_REV)
#define MIN_REV_S ((float)F_CPU / 65536.0f / STEPS_PER_REV)

// Packet flags
#define FL_HOMED    0x01
#define FL_NOINDEX  0x02   // moving but the index sensor stopped firing
#define FL_DROPPED  0x04   // a sample was lost (PC too slow)
#define FL_HOSTLOST 0x08   // watchdog stopped the motor
#define FL_ATSPEED  0x10   // ramp finished, speed is steady
#define FL_REVERSE  0x20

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

#define RING 32                       // must be a power of 2
volatile Sample  ring[RING];
volatile uint8_t ringHead = 0;
volatile uint8_t ringTail = 0;

volatile uint16_t pos = 0;            // step count within one rev
volatile uint16_t sinceIdx = 0;       // steps since the last index pulse
volatile uint16_t revCount = 0;
volatile int8_t   idxErr = 0;
volatile uint8_t  flags = 0;
volatile bool     homing = false;
volatile bool     reverse = false;

bool  streaming = false;
bool  driverOn = false;
bool  running = false;                // Timer1 is producing steps
float curRevS = 0.0f;
float targetRevS = 0.0f;
unsigned long lastRamp = 0;
unsigned long lastRx = 0;
uint8_t seq = 0;
bool adcOk = false;

// raw averaging for the R command
uint8_t rawLeft = 0;
int32_t rawSum = 0, rawMin = 0, rawMax = 0;

char line[20];
uint8_t lineLen = 0;

// ------------------------------- interrupts -------------------------------

// One call per step. Keep it tiny.
ISR(TIMER1_OVF_vect) {
  uint16_t p = pos;
  if (reverse) {
    p = (p == 0) ? (STEPS_PER_REV - 1) : (p - 1);
  } else {
    if (++p >= STEPS_PER_REV) p = 0;
  }
  pos = p;
  if (sinceIdx != 0xFFFF) sinceIdx++;
}

// Index sensor edge. Forward only: in reverse the sensor edge sits at a
// different angle, so it is ignored.
void onIndex() {
  if (reverse) return;
  if (homing) {
    pos = 0;
    idxErr = 0;
    sinceIdx = 0;
    homing = false;
    flags |= FL_HOMED;
    flags &= ~FL_NOINDEX;
    return;
  }
  if (sinceIdx < STEPS_PER_REV / 2) return;   // bounce or noise
  int16_t e = (int16_t)pos;
  if (e > (int16_t)(STEPS_PER_REV / 2)) e -= STEPS_PER_REV;
  if (e > 127) e = 127;
  if (e < -127) e = -127;
  idxErr = (int8_t)e;
  sinceIdx = 0;
  revCount++;
}

// The ADC has a new sample (HX711: DT falls, ADS1220: DRDY falls). Latch
// position and time first, then let other interrupts run while the data
// bits are clocked out, so the step counter never misses a step.
void onDrdy() {
#if ADC_TYPE == 1
  EIMSK &= ~_BV(INT0);                       // DT toggles while we read; ignore it
#endif
  uint16_t p = pos;
  if (TIFR1 & _BV(TOV1)) {                   // a step is pending, count it
    if (reverse) p = (p == 0) ? (STEPS_PER_REV - 1) : (p - 1);
    else if (++p >= STEPS_PER_REV) p = 0;
  }
  uint16_t t = (uint16_t)(micros() >> 2);
  int8_t  ie = idxErr;
  uint8_t fl = flags;
  uint8_t h = ringHead;
  uint8_t n = (h + 1) & (RING - 1);
  bool full = (n == ringTail);
  if (full) flags |= FL_DROPPED;
  sei();

  uint8_t b[3] = {0, 0, 0};
#if ADC_TYPE == 1
  // HX711: 24 data bits, MSB first, then a 25th pulse = channel A, gain 128.
  // The clock is only high with interrupts off (well under the 60 us that
  // would put the chip to sleep).
  for (uint8_t k = 0; k < 3; k++) {
    uint8_t v = 0;
    for (uint8_t i = 0; i < 8; i++) {
      cli();
      HX_SCK_HIGH();
      HX_HOLD();
      uint8_t pin = PIND;
      HX_SCK_LOW();
      sei();
      v = (uint8_t)(v << 1);
      if (pin & _BV(2)) v |= 1;
    }
    b[k] = v;
  }
  cli();
  HX_SCK_HIGH();
  HX_HOLD();
  HX_SCK_LOW();
  EIFR = _BV(INTF0);                         // forget the edges our own read made
  EIMSK |= _BV(INT0);
  sei();
#else
  CS_LOW();
  b[0] = SPI.transfer(0);
  b[1] = SPI.transfer(0);
  b[2] = SPI.transfer(0);
  CS_HIGH();
#endif
  if (full) return;

  ring[h].t = t;
  ring[h].pos = p;
  ring[h].adc[0] = b[0];
  ring[h].adc[1] = b[1];
  ring[h].adc[2] = b[2];
  ring[h].idxErr = ie;
  ring[h].flags = fl;
  ringHead = n;
}

// --------------------------------- ADS1220 ---------------------------------

void adsCommand(uint8_t c) {
  CS_LOW(); SPI.transfer(c); CS_HIGH();
}

bool adsInit() {
  // reg0 0x0E: AIN0 - AIN1, gain 128, PGA on
  // reg1 ADC_REG1: data rate, normal mode, continuous conversion
  // reg2 0xC0: reference = analog supply (ratiometric with the bridge)
  // reg3 0x00: DRDY on its own pin
  const uint8_t cfg[4] = {0x0E, ADC_REG1, 0xC0, 0x00};
  adsCommand(ADS_RESET);
  delay(2);
  CS_LOW();
  SPI.transfer(ADS_WREG | 0x03);             // write 4 registers from reg 0
  for (uint8_t i = 0; i < 4; i++) SPI.transfer(cfg[i]);
  CS_HIGH();
  delayMicroseconds(50);
  uint8_t rb[4];
  adsReadRegs(rb);
  for (uint8_t i = 0; i < 4; i++) if (rb[i] != cfg[i]) return false;
  adsCommand(ADS_START);
  return true;
}

void adsReadRegs(uint8_t *rb) {
  CS_LOW();
  SPI.transfer(ADS_RREG | 0x03);             // read 4 registers from reg 0
  for (uint8_t i = 0; i < 4; i++) rb[i] = SPI.transfer(0xFF);
  CS_HIGH();
}

// ---------------------------------- motor ----------------------------------

void driverEnable(bool on) {
  digitalWrite(PIN_EN, on ? LOW : HIGH);
  driverOn = on;
}

void timerStart(uint16_t top) {
  TCCR1A = 0;
  TCCR1B = 0;
  TCNT1 = 0;
  OCR1A = top;                               // period (buffered, glitch free)
  OCR1B = pulseTicks(top);                   // pulse width
  TIFR1 = _BV(TOV1);
  TIMSK1 = _BV(TOIE1);
  // Fast PWM, TOP = OCR1A, STEP on OC1B (D10), no prescaler
  TCCR1A = _BV(COM1B1) | _BV(WGM11) | _BV(WGM10);
  TCCR1B = _BV(WGM13) | _BV(WGM12) | _BV(CS10);
  running = true;
}

uint16_t pulseTicks(uint16_t top) {
#if STEP_PULSE_TICKS == 0
  return top / 2;                            // 50 % duty for slow optocoupler inputs
#else
  return STEP_PULSE_TICKS;
#endif
}

void timerStop() {
  TCCR1B = 0;                                // stop the clock
  TCCR1A = 0;                                // release D10 (held low)
  TIMSK1 = 0;
  running = false;
}

void applySpeed(float revS) {
  if (revS <= 0.0f) {
    if (running) timerStop();
    return;
  }
  float sps = revS * STEPS_PER_REV;
  float topf = (float)F_CPU / sps - 0.5f;
  uint16_t top;
  if (topf >= (float)MAX_TOP) top = MAX_TOP;
  else if (topf <= (float)MIN_TOP) top = MIN_TOP;
  else top = (uint16_t)topf;
  if (!running) timerStart(top);
  else ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { OCR1A = top; OCR1B = pulseTicks(top); }
}

void setFlag(uint8_t f, bool on) {
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    if (on) flags |= f; else flags &= ~f;
  }
}

void rampTask() {
  unsigned long now = millis();
  if (now - lastRamp < 2) return;
  float dt = (now - lastRamp) * 0.001f;
  lastRamp = now;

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
  uint16_t s;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { s = sinceIdx; }
  if (running && !reverse && !homing && (flags & FL_HOMED) &&
      s > STEPS_PER_REV + STEPS_PER_REV / 4) {
    setFlag(FL_NOINDEX, true);
  }
#endif
}

void stopNow() {
  timerStop();
  curRevS = 0.0f;
  targetRevS = 0.0f;
  homing = false;
  driverEnable(false);
  setFlag(FL_HOMED, false);                  // position is lost once the driver is off
}

// -------------------------------- commands --------------------------------

void reply(const __FlashStringHelper *s) {
  if (!streaming) Serial.println(s);
}

void doHome() {
#if USE_INDEX
  if (reverse) { reply(F("ERR home needs forward direction (D1)")); return; }
  driverEnable(true);
  setFlag(FL_HOMED, false);
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { homing = true; }
  targetRevS = HOME_REV_S;
  unsigned long t0 = millis();
  unsigned long limit = (unsigned long)(3000.0f / HOME_REV_S) + 2000UL;  // about 3 revs
  while (homing && millis() - t0 < limit) {
    rampTask();
    drainSamples();
    while (Serial.available()) { Serial.read(); lastRx = millis(); }
  }
  targetRevS = 0.0f;
  if (homing) {
    homing = false;
    reply(F("ERR no index pulse. Check the sensor on D3."));
  } else {
    reply(F("HOMED"));
  }
#else
  // No sensor: the crank must be set by hand to full extension first.
  driverEnable(true);
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { pos = 0; sinceIdx = 0; idxErr = 0; }
  setFlag(FL_HOMED, true);
  reply(F("HOMED MANUAL"));
#endif
}

void handleLine() {
  line[lineLen] = 0;
  char c = line[0];
  switch (c) {
    case '?':
      if (!streaming) {
        Serial.print(F("DYNO2 spr=")); Serial.print(STEPS_PER_REV);
        Serial.print(F(" idx=")); Serial.print(USE_INDEX);
        Serial.print(F(" sps=")); Serial.print(ADC_SPS);
        Serial.print(F(" maxrps=")); Serial.print(MAX_REV_S, 3);
        Serial.print(F(" minrps=")); Serial.print(MIN_REV_S, 4);
        Serial.print(F(" adc=")); Serial.print(adcOk ? 1 : 0);
        Serial.print(F(" type=")); Serial.println(F(ADC_NAME));
      }
      break;
    case 'G':
      if (!streaming) {
#if ADC_TYPE == 2
        // Pause sampling so the register read does not collide with data reads.
        detachInterrupt(digitalPinToInterrupt(PIN_DRDY));
        uint8_t rb[4];
        adsReadRegs(rb);
        attachInterrupt(digitalPinToInterrupt(PIN_DRDY), onDrdy, FALLING);
        Serial.print(F("REG"));
        for (uint8_t i = 0; i < 4; i++) {
          Serial.print(' ');
          if (rb[i] < 16) Serial.print('0');
          Serial.print(rb[i], HEX);
        }
        Serial.println();
#else
        Serial.println(F("REG HX711 (no registers to read)"));
#endif
      }
      break;
    case 'E':
      if (line[1] == '1') driverEnable(true);
      else stopNow();
      reply(F("OK"));
      break;
    case 'H':
      doHome();
      break;
    case 'D':
      if (running) { reply(F("ERR stop first")); break; }
      ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { reverse = (line[1] == '0'); }
      digitalWrite(PIN_DIR, reverse ? !DIR_FWD_LEVEL : DIR_FWD_LEVEL);
      setFlag(FL_REVERSE, reverse);
      reply(F("OK"));
      break;
    case 'V': {
      float v = atof(line + 1);
      if (v < 0.0f) v = 0.0f;
      if (v > 0.0f && v < MIN_REV_S) v = MIN_REV_S;
      if (v > MAX_REV_S) v = MAX_REV_S;
      if (v > 0.0f && !driverOn) driverEnable(true);
      targetRevS = v;
      reply(F("OK"));
      break;
    }
    case 'S':
      if (line[1] == '1') {
        setFlag(FL_DROPPED | FL_HOSTLOST, false);
        lastRx = millis();
        streaming = true;
      } else {
        streaming = false;
        Serial.flush();
        Serial.println(F("OK"));
      }
      break;
    case 'R':
      if (!streaming) { rawSum = 0; rawLeft = 128; }
      break;
    case 'C':
      if (!streaming) { Serial.print(F("TEMP ")); Serial.println(analogRead(A0)); }
      break;
    case 'P':
      if (!streaming) {
        uint16_t p, r; int8_t e; uint8_t f;
        ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { p = pos; r = revCount; e = idxErr; f = flags; }
        Serial.print(F("STAT pos=")); Serial.print(p);
        Serial.print(F(" rev=")); Serial.print(r);
        Serial.print(F(" idxerr=")); Serial.print(e);
        Serial.print(F(" flags=")); Serial.print(f, HEX);
        Serial.print(F(" rps=")); Serial.println(curRevS, 3);
      }
      break;
    case 'X':
      stopNow();
      reply(F("OK"));
      break;
    default:
      break;                                  // K and anything else: keep-alive only
  }
}

void serialTask() {
  while (Serial.available()) {
    char c = (char)Serial.read();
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

// Move samples from the interrupt ring to the PC (or to the R average).
void drainSamples() {
  while (ringTail != ringHead) {
    uint8_t i = ringTail;
    uint8_t pk[12];
    pk[0] = 0xA5;
    pk[1] = seq;
    pk[2] = (uint8_t)(ring[i].t & 0xFF);
    pk[3] = (uint8_t)(ring[i].t >> 8);
    pk[4] = (uint8_t)(ring[i].pos & 0xFF);
    pk[5] = (uint8_t)(ring[i].pos >> 8);
    pk[6] = ring[i].adc[0];
    pk[7] = ring[i].adc[1];
    pk[8] = ring[i].adc[2];
    pk[9] = (uint8_t)ring[i].idxErr;
    pk[10] = ring[i].flags;
    ringTail = (i + 1) & (RING - 1);

    if (streaming) {
      uint8_t x = 0;
      for (uint8_t k = 1; k < 11; k++) x ^= pk[k];
      pk[11] = x;
      Serial.write(pk, 12);
      seq++;
    } else if (rawLeft) {
      int32_t v = ((int32_t)pk[6] << 16) | ((int32_t)pk[7] << 8) | pk[8];
      if (v & 0x800000L) v -= 0x1000000L;
      if (rawLeft == 128) { rawMin = v; rawMax = v; }
      if (v < rawMin) rawMin = v;
      if (v > rawMax) rawMax = v;
      rawSum += v;                            // 128 * 2^23 fits in 32 bits
      if (--rawLeft == 0) {
        Serial.print(F("RAW ")); Serial.print(rawSum / 128);
        Serial.print(' '); Serial.print(rawMin);
        Serial.print(' '); Serial.println(rawMax);
      }
    }
  }
}

// ---------------------------------- setup ----------------------------------

void setup() {
  pinMode(PIN_EN, OUTPUT);
  digitalWrite(PIN_EN, HIGH);                 // driver off at power-up
  pinMode(PIN_DIR, OUTPUT);
  digitalWrite(PIN_DIR, DIR_FWD_LEVEL);
  pinMode(PIN_STEP, OUTPUT);                  // also keeps the Nano as SPI master
  digitalWrite(PIN_STEP, LOW);
  pinMode(PIN_CS, OUTPUT);
  CS_HIGH();
  pinMode(PIN_DRDY, INPUT_PULLUP);
  pinMode(PIN_INDEX, INPUT_PULLUP);

  Serial.begin(BAUD);
#if ADC_TYPE == 1
  pinMode(PIN_HXSCK, OUTPUT);
  HX_SCK_LOW();                               // low = HX711 awake
  adcOk = false;
  for (uint16_t i = 0; i < 1500 && !adcOk; i++) {   // DT goes low when a sample is ready
    if (digitalRead(PIN_DRDY) == LOW) adcOk = true;
    delay(1);
  }
#else
  SPI.begin();
  SPI.beginTransaction(SPISettings(2000000, MSBFIRST, SPI_MODE1));  // stays set
  delay(50);
  adcOk = adsInit();
#endif
  attachInterrupt(digitalPinToInterrupt(PIN_DRDY), onDrdy, FALLING);
#if USE_INDEX
  attachInterrupt(digitalPinToInterrupt(PIN_INDEX), onIndex, INDEX_EDGE);
#endif

  Serial.println(adcOk ? F("DYNO2 ready") : F("DYNO2 ERR ADC not answering. Check its wiring."));
  lastRamp = millis();
  lastRx = millis();
}

void loop() {
  serialTask();
  rampTask();
  drainSamples();
}
