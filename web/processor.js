// Batch a 16 kHz microphone stream into 20 ms frames. Output stays silent.
class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Float32Array(320);
    this.index = 0;
  }

  process(inputs) {
    const channel = inputs[0][0];
    if (channel) {
      for (const sample of channel) {
        this.frame[this.index++] = sample;
        if (this.index === this.frame.length) {
          this.port.postMessage(this.frame, [this.frame.buffer]);
          this.frame = new Float32Array(320);
          this.index = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("spreeair-capture", Capture);
