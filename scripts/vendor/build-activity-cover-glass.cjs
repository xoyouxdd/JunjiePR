// Run with esbuild 0.27.0 on Node's module path.
// The three pinned upstream source files are inputs to this build, never browser requests.
// Optional argument: the root of a local checkout of the pinned revision.
const fs = require('node:fs/promises');
const path = require('node:path');
const { build } = require('esbuild');

const revision = 'bd3f6213581817b8f376e4183882c1b5e5683b1c';
const upstream = `https://raw.githubusercontent.com/bilalgursen/liquid-glass/${revision}/`;
const output = path.resolve(__dirname, '../../backend/app/static/vendor/liquid-glass');
const files = ['glass-layer.tsx', 'engine.ts', 'dom-snapshot.ts'];

async function readUpstream(file) {
  if (process.argv[2]) return fs.readFile(path.join(process.argv[2], file), 'utf8');
  const response = await fetch(upstream + file, { signal: AbortSignal.timeout(15000) });
  if (!response.ok) throw new Error(`${file}: HTTP ${response.status}`);
  return response.text();
}

function change(source, before, after) {
  if (!source.includes(before)) throw new Error(`Upstream adaptation no longer matches: ${before}`);
  return source.replace(before, after);
}

function scopeEngine(source) {
  // Abort the shared renderer's page-level inputs on navigation and release its WebGL context.
  const firstListener = '  window.addEventListener(\n    \'pointermove\',';
  const start = source.indexOf(firstListener);
  const end = source.indexOf('  return {\n    add: (v)', start);
  if (start < 0 || end < 0) throw new Error('Upstream engine event registration changed');
  let listeners = source.slice(start, end)
    .replaceAll('window.addEventListener(', 'listen(window, ')
    .replaceAll('document.documentElement.addEventListener(', 'listen(document.documentElement, ')
    .replaceAll("window.matchMedia('(prefers-color-scheme: dark)').addEventListener(", "listen(window.matchMedia('(prefers-color-scheme: dark)'), ")
    .replaceAll('glCanvas.addEventListener(', 'listen(glCanvas, ');
  listeners = change(listeners, 'new MutationObserver(invalidateAll).observe(document.documentElement, {',
    'const themeObserver = new MutationObserver(invalidateAll)\n  themeObserver.observe(document.documentElement, {');
  listeners = change(listeners, 'new MutationObserver(invalidateAll).observe(document.body, {',
    'themeObserver.observe(document.body, {');
  listeners = change(listeners, "'webglcontextlost', () => {\n    dead = true",
    "'webglcontextlost', () => {\n    dead = true\n    stopInputs()");

  const inputScope = `  const inputScope = new AbortController()
  const listen = (target: EventTarget, type: string, callback: EventListener, options?: boolean | AddEventListenerOptions) => {
    const settings = typeof options === 'boolean' ? { capture: options } : options
    target.addEventListener(type, callback, { ...settings, signal: inputScope.signal })
  }
  const stopInputs = () => {
    inputScope.abort()
    themeObserver.disconnect()
    cancelAnimationFrame(raf)
    raf = 0
  }

`;
  const dispose = `  releaseEngine = () => {
    dead = true
    stopInputs()
    gl.getExtension('WEBGL_lose_context')?.loseContext()
  }

`;
  const scoped = change(source.slice(0, start) + inputScope + listeners + dispose + source.slice(end),
    'if (!raf && !dead) raf = requestAnimationFrame(frame)',
    'if (!raf && !dead && (views.size || drivers.size)) raf = requestAnimationFrame(frame)');
  return change(scoped, 'let engine: GlassEngine | null | undefined', `
let engine: GlassEngine | null | undefined
let releaseEngine: (() => void) | undefined

export function disposeGlassEngine() {
  releaseEngine?.()
  releaseEngine = undefined
  engine = undefined
}`);
}

function templateCss(source, name) {
  const match = source.match(new RegExp('export const ' + name + ' = `([\\s\\S]*?)`'));
  if (!match) throw new Error(`Missing upstream CSS: ${name}`);
  return match[1];
}

function section(source, first, last) {
  const start = source.indexOf(first);
  const end = source.indexOf(last, start);
  if (start < 0 || end < 0) throw new Error(`Upstream section changed: ${first}`);
  return source.slice(start, end);
}

function convertLayer(layer) {
  // Reuse the original layer's attachment, event handlers and teardown without React.
  // The cover has fixed optics, so hooks for swapping labels and triggering pulses aren't needed.
  const support = section(layer, 'import { drawAround,', '/** The CSS the glass relies on.');
  const signature = section(layer, 'export function GlassLayer({', '  const canvasRef = ')
    .replace('GlassLayer({', 'attachGlassLayer(canvas: HTMLCanvasElement, {')
    .replace('  pulse,\n  pulseHold,\n', '');
  const room = section(layer, '  const roomX = ', '  // Tint, frost and optics');
  const body = section(layer, '    const host = canvas?.parentElement', '  }, [material, backdrop')
    .replaceAll('dropletRef.current', 'droplet')
    .replaceAll('tuneRef.current.optics', 'optics')
    .replaceAll('tuneRef.current.restHeight', 'restHeight')
    .replace('const { tint, blur, optics: o } = tuneRef.current', 'const o = optics')
    .replace(/    pokeRef\.current = dirty[\s\S]*?(?=    \/\/ \(See `lightGlass`\.\))/, '')
    .replace(/      (?:pokeRef|pulseRef|nodRef)\.current = null\n/g, '');
  if (/\w+Ref\.current/.test(body)) throw new Error('Upstream layer still uses React refs');
  return support + signature + room + body + '}\n';
}

async function main() {
  const [layer, engine, snapshot, license] = await Promise.all([
    ...files.map(name => readUpstream('src/components/liquid-glass/' + name)),
    readUpstream('LICENSE'),
  ]);
  const css = templateCss(layer, 'GLASS_CSS').replace('${TEMPO_CSS}', templateCss(engine, 'TEMPO_CSS'));
  const canvasCss = '.activity-cover-glass-canvas{position:absolute;z-index:-1;max-width:none;pointer-events:none;width:0;height:0}';
  const source = new Map([
    [files[0], convertLayer(layer)],
    [files[1], scopeEngine(engine)],
    [files[2], snapshot],
  ]);
  const result = await build({
    entryPoints: [path.join(__dirname, 'activity-cover-glass.ts')],
    bundle: true,
    minify: true,
    target: 'es2020',
    format: 'iife',
    globalName: 'activityCoverGlass',
    banner: { js: `/*! Liquid Glass UI @ ${revision}, MIT. Built by scripts/vendor/build-activity-cover-glass.cjs. */` },
    legalComments: 'inline',
    write: false,
    plugins: [{
      name: 'pinned-liquid-glass',
      setup(plugin) {
        plugin.onResolve({ filter: /^\.\// }, ({ path: request, importer }) => {
          if (!request.startsWith('./liquid-glass/') && !source.has(importer)) return;
          const file = files.find(name => name.slice(0, name.indexOf('.')) === path.posix.basename(request));
          if (!file) throw new Error(`Unknown upstream input: ${request}`);
          return { path: file, namespace: 'liquid-glass' };
        });
        plugin.onLoad({ filter: /.*/, namespace: 'liquid-glass' }, ({ path: file }) => ({
          contents: source.get(file),
          loader: file.endsWith('.tsx') ? 'tsx' : 'ts',
          resolveDir: __dirname,
        }));
      },
    }],
  });
  await fs.mkdir(output, { recursive: true });
  await Promise.all([
    fs.writeFile(path.join(output, 'activity-cover.min.js'), result.outputFiles[0].contents),
    fs.writeFile(path.join(output, 'activity-cover.css'), `/* Liquid Glass UI @ ${revision}, MIT. See LICENSE. */\n${css.trim()}\n${canvasCss}\n`),
    fs.writeFile(path.join(output, 'LICENSE'), license),
  ]);
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
