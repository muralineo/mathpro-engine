/**
 * TimelineManager — Master paused GSAP timeline with deterministic
 * frame-to-time mapping, playback controls, and bidirectional seeking.
 */

import gsap from 'gsap';

export class TimelineManager {
  constructor({ duration = 10, fps = 30, onSeek = null, windowRef = null } = {}) {
    this.duration = duration;
    this.fps = fps;
    this.totalFrames = Math.max(1, Math.round(duration * fps));
    this.currentTime = 0;
    this.isPlaying = false;
    this.timeline = gsap.timeline({ paused: true });
    this._seekListeners = new Set();
    this._playListeners = new Set();
    this._rafId = null;
    this._lastWallMs = 0;
    this._window = windowRef || (typeof window !== 'undefined' ? window : null);

    if (typeof onSeek === 'function') {
      this._seekListeners.add(onSeek);
    }
  }

  configure({ duration, fps }) {
    this.pause();
    this.duration = Math.max(0.001, duration);
    this.fps = Math.max(1, Math.round(fps || 30));
    this.totalFrames = Math.max(1, Math.round(this.duration * this.fps));
    this.currentTime = 0;
    this.timeline.kill();
    this.timeline = gsap.timeline({ paused: true });
    return this.timeline;
  }

  getTimeline() {
    return this.timeline;
  }

  clampTime(time) {
    if (!Number.isFinite(time)) return 0;
    return Math.max(0, Math.min(this.duration, time));
  }

  frameIndexToTime(frameIndex) {
    if (frameIndex < 0) throw new RangeError('frameIndex must be >= 0');
    return frameIndex / this.fps;
  }

  timeToFrameIndex(time) {
    return Math.round(this.clampTime(time) * this.fps);
  }

  /**
   * Lock initial timeline state after all tweens are registered so backward
   * seeks always return to the exact initial property values.
   */
  finalize() {
    // Ensure timeline spans the full configured duration
    const pad = { v: 0 };
    this.timeline.to(pad, { v: 1, duration: 0.001 }, Math.max(0, this.duration - 0.001));
    this.timeline.progress(1, true).progress(0, true);
    this.seek(0);
  }

  seek(time) {
    const clamped = this.clampTime(time);
    this.currentTime = clamped;
    this.timeline.seek(clamped, false);
    for (const cb of this._seekListeners) {
      cb(clamped, this.timeToFrameIndex(clamped));
    }
    return clamped;
  }

  seekFrame(frameIndex) {
    return this.seek(this.frameIndexToTime(frameIndex));
  }

  play() {
    if (this.isPlaying) return;
    if (this.currentTime >= this.duration - 1e-4) {
      this.seek(0);
    }
    this.isPlaying = true;
    this._emitPlayState();
    this._lastWallMs = typeof performance !== 'undefined' ? performance.now() : Date.now();
    this._scheduleTick();
  }

  pause() {
    if (!this.isPlaying && this._rafId === null) return;
    this.isPlaying = false;
    if (this._rafId !== null && this._window?.cancelAnimationFrame) {
      this._window.cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }
    this._emitPlayState();
  }

  togglePlay() {
    if (this.isPlaying) {
      this.pause();
    } else {
      this.play();
    }
    return this.isPlaying;
  }

  restart() {
    this.pause();
    this.seek(0);
  }

  _scheduleTick() {
    if (!this.isPlaying || !this._window?.requestAnimationFrame) return;
    this._rafId = this._window.requestAnimationFrame((now) => {
      if (!this.isPlaying) return;
      const currentMs = typeof now === 'number' ? now : Date.now();
      const dt = Math.max(0, (currentMs - this._lastWallMs) / 1000);
      this._lastWallMs = currentMs;
      const nextTime = this.currentTime + dt;
      if (nextTime >= this.duration) {
        this.seek(this.duration);
        this.pause();
        return;
      }
      this.seek(nextTime);
      this._scheduleTick();
    });
  }

  onSeek(cb) {
    this._seekListeners.add(cb);
    return () => this._seekListeners.delete(cb);
  }

  onPlayStateChange(cb) {
    this._playListeners.add(cb);
    return () => this._playListeners.delete(cb);
  }

  _emitPlayState() {
    for (const cb of this._playListeners) {
      cb(this.isPlaying);
    }
  }

  dispose() {
    this.pause();
    this.timeline.kill();
    this._seekListeners.clear();
    this._playListeners.clear();
  }
}
