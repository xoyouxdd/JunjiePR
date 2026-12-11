import { attachGlassLayer, type GlassOptics } from './liquid-glass/glass-layer';
import { disposeGlassEngine } from './liquid-glass/engine';

const coverOptics: GlassOptics = {
  bendMode: 'bezel',
  bendDepth: 0.56,
  refraction: 2.55,
  zoom: 1.2,
  dispersion: 0.6,
  clearBlur: 0.08,
  clearBlurEdge: 0.8,
  rimShine: 0.85,
  borderColor: '#fff0d7',
  borderAlpha: 0.38,
};

export function mountActivityCoverGlass(host: HTMLElement) {
  // The native summary remains the only interactive control.
  const canvas = document.createElement('canvas');
  canvas.className = 'activity-cover-glass-canvas';
  canvas.setAttribute('aria-hidden', 'true');
  host.setAttribute('data-glass-host', '');
  host.prepend(canvas);
  const removeCanvas = () => {
    canvas.remove();
    host.removeAttribute('data-glass-host');
  };
  try {
    const detach = attachGlassLayer(canvas, { backdrop: 'summary', tint: 0.16, optics: coverOptics, pull: false });
    if (!detach) removeCanvas();
    return () => {
      detach?.();
      removeCanvas();
    };
  } catch (error) {
    removeCanvas();
    throw error;
  }
}

export function disposeActivityCoverGlass() {
  disposeGlassEngine();
}
