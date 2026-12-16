const RATE = 16000;
const MAX_SECONDS = 25;
const FRAME_MS = 20;
const stopTracks = stream => stream?.getTracks().forEach(track => track.stop());

export class Voice {
  constructor({ onState, onClip, onError, onLevel, onFinished }) {
    this.events = { onState, onClip, onError, onLevel, onFinished };
    this.state = "idle";
  }

  get recording() {
    return this.state === "listening";
  }

  change(state) {
    if (this.state === state) return;
    this.state = state;
    this.events.onState(state);
  }

  async start() {
    this.cancel();
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
      this.events.onError("Microphone unavailable. Use HTTPS or localhost, or type your reply.");
      return;
    }
    const job = {
      pcm: new DataView(new ArrayBuffer(RATE * MAX_SECONDS * 2)),
      bytes: 0, speechMs: 0, quietMs: 0,
    };
    this.capture = job;
    this.change("requesting");
    try {
      const ctx = job.context = new AudioContext({ sampleRate: RATE });
      const permission = navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      }).then(stream => {
        // Permission can arrive after a hangup, a failed setup or another call.
        if (this.capture !== job) return stopTracks(stream);
        job.stream = stream;
        stream.getAudioTracks()[0].onended = () => this.failed(job);
      });
      const module = new URL("./processor.js", import.meta.url);
      await Promise.all([permission, ctx.resume(), ctx.audioWorklet.addModule(module)]);
      if (this.capture !== job) return;
      const node = job.node = new AudioWorkletNode(ctx, "spreeair-capture");
      node.port.onmessage = event => this.frame(job, event.data);
      node.onprocessorerror = () => this.failed(job);
      ctx.createMediaStreamSource(job.stream).connect(node).connect(ctx.destination);
      job.timer = setTimeout(() => this.stop(), MAX_SECONDS * 1000);
      this.change("listening");
    } catch (error) {
      this.failed(job, error.name === "NotAllowedError");
    }
  }

  failed(job, denied = false) {
    if (this.capture !== job) return;
    this.cancel();
    this.events.onError(denied
      ? "Allow microphone access in your browser, or type your reply."
      : "Microphone unavailable. Check your input device or type your reply.");
  }

  frame(job, samples) {
    if (this.capture !== job) return;
    let energy = 0;
    for (const sample of samples) {
      energy += sample * sample;
      const value = Math.max(-32768, Math.min(32767, Math.round(sample * 32768)));
      job.pcm.setInt16(job.bytes, value, true);
      job.bytes += 2;
    }
    const rms = Math.sqrt(energy / samples.length);
    this.events.onLevel(Math.min(1, rms * 10));
    if (rms > 0.008) {
      job.speechMs += FRAME_MS;
      job.quietMs = 0;
    } else {
      job.quietMs += FRAME_MS;
    }
    if (job.bytes === job.pcm.byteLength || (job.speechMs >= 160 && job.quietMs >= 1400)) {
      this.stop();
    }
  }

  stop() {
    const job = this.capture;
    if (!job) return;
    const wasRecording = this.recording;
    this.cancel();
    if (!wasRecording) return;
    if (job.speechMs < 160) {
      this.events.onError("No clear speech detected. Try again or type your reply.");
      return;
    }
    this.events.onClip(job.pcm.buffer.slice(0, job.bytes));
  }

  cancel() {
    const job = this.capture;
    this.capture = null;
    if (job) {
      clearTimeout(job.timer);
      job.node?.port.close();
      stopTracks(job.stream);
      job.context?.close().catch(() => {});
      this.events.onLevel(0);
    }
    this.clearPlayback();
    this.change("idle");
  }

  clearPlayback() {
    clearTimeout(this.speechTimer);
    const current = this.playback;
    this.playback = null;
    if (current?.audio) {
      current.audio.pause();
      current.audio.removeAttribute("src");
      current.audio.load();
    } else if (current) {
      window.speechSynthesis?.cancel();
    }
  }

  speak(text, url = null) {
    this.cancel();
    if (!text) return;
    this.change("speaking");
    this.play(text, url);
  }

  play(text, url) {
    const current = this.playback = {};
    const failed = () => {
      if (this.playback !== current) return;
      this.clearPlayback();
      if (url) return this.play(text, null);
      this.change("idle");
      this.events.onError("Audio playback unavailable. Follow the conversation in text.");
    };
    const started = () => {
      if (this.playback !== current) return;
      clearTimeout(this.speechTimer);
      this.speechTimer = setTimeout(failed, 15000 + text.length * 130);
    };
    const ended = () => {
      if (this.playback !== current) return;
      clearTimeout(this.speechTimer);
      this.playback = null;
      this.change("idle");
      this.events.onFinished?.();
    };
    this.speechTimer = setTimeout(failed, 4500);
    try {
      if (url) {
        const audio = current.audio = new Audio();
        audio.onplaying = started;
        audio.onended = ended;
        audio.onerror = failed;
        audio.src = url;
        audio.play().catch(failed);
        return;
      }
      const synth = window.speechSynthesis;
      if (!synth || !window.SpeechSynthesisUtterance) return failed();
      const line = new SpeechSynthesisUtterance(text);
      line.lang = "en-US";
      const voice = synth.getVoices().find(v => v.localService && /^en\b/i.test(v.lang));
      if (voice) line.voice = voice;
      line.onstart = started;
      line.onend = ended;
      line.onerror = failed;
      synth.speak(line);
    } catch {
      failed();
    }
  }
}
