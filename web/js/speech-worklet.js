/* SPDX-License-Identifier: AGPL-3.0-only */
/* Hands the microphone's sound to the page, about 20 ms at a time (ui-speech.js). */
registerProcessor("accuretta-microphone", class extends AudioWorkletProcessor {
  constructor() { super(); this.block = new Float32Array(1024); this.filled = 0; }
  process([input]) {
    const sound = input[0];
    if (!sound) return true;
    let at = 0;
    while (at < sound.length) {
      const n = Math.min(sound.length - at, this.block.length - this.filled);
      this.block.set(sound.subarray(at, at + n), this.filled);
      this.filled += n; at += n;
      if (this.filled === this.block.length) {
        this.port.postMessage(this.block, [this.block.buffer]);
        this.block = new Float32Array(1024); this.filled = 0;
      }
    }
    return true;
  }
});
