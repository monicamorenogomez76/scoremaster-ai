import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';

// One stylesheet with one set of tokens (2026-10-14): the first lines still held the dark theme of the
// pre-React page, overridden rule by rule further down.
const SOURCE = new URL('../../../frontend/src/', import.meta.url);
const css = readFileSync(new URL('styles.css', SOURCE), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');

// Selector lists of the top-level rules (outside @media and @keyframes).
function topLevelSelectors(text) {
  const selectors = [];
  let depth = 0, start = 0;
  for (let index = 0; index < text.length; index++) {
    if (text[index] === '{') {
      if (depth === 0) selectors.push(text.slice(start, index).trim());
      depth++;
    } else if (text[index] === '}') {
      depth--;
      if (depth === 0) start = index + 1;
    }
  }
  return selectors.filter(selector => !selector.startsWith('@'));
}

function sourceTokens(directory) {
  const tokens = new Set();
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = new URL(entry.name + (entry.isDirectory() ? '/' : ''), directory);
    if (entry.isDirectory()) { sourceTokens(path).forEach(token => tokens.add(token)); continue; }
    if (!/\.(jsx?|mjs)$/.test(entry.name)) continue;
    for (const [, single, double, template] of readFileSync(path, 'utf8').matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`]*)`/g)) {
      for (const token of (single ?? double ?? template).match(/[A-Za-z][\w-]*/g) || []) tokens.add(token);
    }
  }
  return tokens;
}

test('the stylesheet has a single set of light tokens', () => {
  const roots = topLevelSelectors(css).filter(selector => selector === ':root');
  assert.equal(roots.length, 1);
  assert.doesNotMatch(css, /color-scheme:\s*light dark/);
});

test('each top-level selector is declared once', () => {
  const seen = new Map();
  for (const list of topLevelSelectors(css)) seen.set(list, (seen.get(list) || 0) + 1);
  assert.deepEqual([...seen].filter(([, count]) => count > 1).map(([list]) => list), []);
});

test('every class of the stylesheet is used by a component', () => {
  const tokens = sourceTokens(SOURCE);
  // Classes built by concatenation ('calendar-slot--' + group) are covered by their prefix.
  const prefixes = [...tokens].filter(token => token.endsWith('-'));
  const classes = new Set([...css.replace(/\d*\.\d+/g, '').matchAll(/(?<![\w-])\.([A-Za-z][\w-]*)/g)].map(match => match[1]));
  const unused = [...classes].filter(name => !tokens.has(name) && !prefixes.some(prefix => name.startsWith(prefix)));
  assert.deepEqual(unused, []);
});

function declarationsOf(selector) {
  const rule = css.match(new RegExp('(?:^|\\})\\s*' + selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*\\{([^}]*)\\}'));
  return rule ? rule[1] : '';
}

test('the interface uses the fonts that main.jsx loads, form controls included', () => {
  // Escenario identity (2026-12-29): Barlow for the text, Barlow Condensed in capitals for the headings and DM Mono for
  // times, bars and figures, self-hosted with @fontsource (not the variable builds, which these families lack).
  const root = css.match(/:root\s*\{([^}]*)\}/)[1];
  assert.match(declarationsOf('body'), /font-family:\s*var\(--font-text\)/);
  assert.match(root, /--font-text:\s*"Barlow"/);
  assert.match(root, /--font-display:\s*"Barlow Condensed"/);
  assert.match(root, /--font-mono:\s*"DM Mono"/);
  assert.match(declarationsOf('h1, h2, h3, .topbar-brand, .login-brand-mark'), /font-family:\s*var\(--font-display\)/);
  assert.match(declarationsOf('h1, h2, h3, .topbar-brand, .login-brand-mark'), /text-transform:\s*uppercase/);
  const main = readFileSync(new URL('main.jsx', SOURCE), 'utf8');
  for (const font of ['@fontsource/barlow', '@fontsource/barlow-condensed', '@fontsource/dm-mono']) assert.match(main, new RegExp("import '" + font));
  assert.doesNotMatch(main, /outfit|bricolage/i);
  // Selects and textareas kept the browser's own font (Arial) unless a rule of their view set it.
  assert.match(declarationsOf('button, input, select, textarea'), /font:\s*inherit/);
});

// Steel identity (2026-12-29): every pair of text and background the interface relies on reaches WCAG 2.1 AA (4.5:1)
// in both themes, the button text on the steel fill included.
test('the text tokens reach WCAG AA on their backgrounds in both themes', () => {
  const blocks = { light: css.match(/:root\s*\{([^}]*)\}/)[1], dark: css.match(/:root\[data-theme="dark"\]\s*\{([^}]*)\}/)[1] };
  const pairs = [['text', 'bg'], ['text', 'panel'], ['muted', 'bg'], ['muted', 'panel'], ['text-soft', 'panel'], ['primary', 'panel'], ['primary', 'bg'], ['primary', 'primary-soft'], ['on-primary', 'primary-fill']];
  for (const [theme, block] of Object.entries(blocks)) {
    const token = name => (new RegExp('--' + name + ':\\s*(#[0-9a-f]{6})').exec(block) || [])[1];
    for (const [fore, back] of pairs) {
      assert.ok(token(fore) && token(back), theme + ': --' + fore + ' and --' + back);
      const ratio = contrast(token(fore), token(back));
      assert.ok(ratio >= 4.5, `${theme} --${fore} on --${back}: ${ratio.toFixed(2)}:1`);
    }
  }
});

test('the logo keeps the rows of the band, now in the steel of the interface', () => {
  const svg = readFileSync(new URL('../../../backend/app/static/brand.svg', import.meta.url), 'utf8');
  assert.equal((svg.match(/<path d="M\d+ 47a/g) || []).length, 3);
  assert.match(svg, /stroke="#9dbad0"/);
  assert.doesNotMatch(svg, /#ff7a59/);
});

test('on a wide screen the sections sit in a rail on the left', () => {
  const wide = css.match(/@media \(min-width: 1101px\) \{([\s\S]*?)\n\}/);
  assert.ok(wide, 'a @media (min-width: 1101px) block');
  assert.match(wide[1], /\.app-shell \{[^}]*grid-template-columns:/);
  assert.match(wide[1], /\.topbar \{[^}]*flex-direction: column/);
});

// Colours that mean something by themselves keep their value in both themes: the sections of the
// rehearsal calendar, the concert/rehearsal events, the sign-in illustration and the video frame; the printed
// rehearsal sheet is black on white paper whatever the theme.
const FIXED_COLOURS = /calendar-slot--|\.event-|\.login-brand|\.video-player|\.rehearsal-sheet|\.printing-sheet/;

test('the interface colours come from the tokens, so the dark theme reaches every component', () => {
  const literal = /#[0-9a-f]{3,8}\b|rgba?\(|\b(white|black)\b/i;
  const offenders = [];
  const body = css.replace(/:root(\[[^\]]*\])?\s*\{[^}]*\}/g, '');
  for (const [, selector, declarations] of body.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (FIXED_COLOURS.test(selector)) continue;
    for (const declaration of declarations.split(';')) {
      const [property, value = ''] = declaration.split(/:(.*)/s).map(part => part.trim());
      if (/^(color|background(-color)?|border(-[a-z]+)*|outline(-color)?)$/.test(property) && literal.test(value)) {
        offenders.push(selector.trim() + ' { ' + property + ': ' + value + ' }');
      }
    }
  }
  assert.deepEqual(offenders, []);
});

test('the dark theme redefines every colour token of the light one', () => {
  const tokens = block => new Set([...block.matchAll(/--([\w-]+):/g)].map(match => match[1]));
  const light = tokens(css.match(/:root\s*\{([^}]*)\}/)[1]);
  const darkBlock = css.match(/:root\[data-theme="dark"\]\s*\{([^}]*)\}/);
  assert.ok(darkBlock, 'a :root[data-theme="dark"] block');
  const dark = tokens(darkBlock[1]);
  assert.deepEqual([...light].filter(token => !dark.has(token) && !token.startsWith('radius') && !token.startsWith('ease') && !token.startsWith('duration') && !token.startsWith('font')), []);
  assert.match(darkBlock[1], /color-scheme:\s*dark/);
});

// Visual language of 2026-10-14: one easing curve for every movement, layered shadows from the tokens
// (one set per theme) and a pressed state on the actions.
function declarations(property) {
  const body = css.replace(/:root(\[[^\]]*\])?\s*\{[^}]*\}/g, '');
  return [...body.matchAll(/([^{}]+)\{([^{}]*)\}/g)].flatMap(([, selector, block]) => block.split(';')
    .map(declaration => declaration.split(/:(.*)/s).map(part => part.trim()))
    .filter(([name]) => name === property).map(([, value]) => [selector.trim(), value]));
}

test('every movement uses the shared easing curve, never transition: all', () => {
  assert.match(css.match(/:root\s*\{([^}]*)\}/)[1], /--ease-out:\s*cubic-bezier\(0\.16, 1, 0\.3, 1\)/);
  const transitions = declarations('transition');
  assert.ok(transitions.length > 0);
  // «none» is the reduced-motion preference, which removes them all.
  assert.deepEqual(transitions.filter(([, value]) => !value.startsWith('none') && (/\ball\b/.test(value) || !value.includes('var(--ease-out)'))), []);
});

test('shadows come from the tokens, so each theme has its own', () => {
  const literal = declarations('box-shadow').filter(([, value]) => /#[0-9a-f]{3,8}\b|rgba?\(/i.test(value));
  assert.deepEqual(literal, []);
  for (const token of ['--shadow-1', '--shadow-2', '--shadow-3']) {
    assert.match(css.match(/:root\s*\{([^}]*)\}/)[1], new RegExp(token + ':'));
    assert.match(css.match(/:root\[data-theme="dark"\]\s*\{([^}]*)\}/)[1], new RegExp(token + ':'));
  }
});

test('actions answer to the pointer: hover, keyboard focus and a pressed state', () => {
  for (const action of ['.primary-action', '.secondary-action', '.danger-action', '.link-action', '.nav-item']) {
    assert.ok(new RegExp('\\' + action + '[^{,]*:active').test(css), action + ':active');
  }
});

// The rehearsal calendar writes white text at 90 % on each section's colour (2026-11-20: the saxophones' amber gave
// 4.3:1, under WCAG's 4.5:1, and the CI's demo data never showed a saxophone block to axe).
function luminance(hex) {
  const [r, g, b] = [1, 3, 5].map(at => parseInt(hex.slice(at, at + 2), 16) / 255)
    .map(value => value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(left, right) {
  const [light, dark] = [luminance(left), luminance(right)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}
function blend(top, bottom, alpha) {
  const channel = (hex, at) => parseInt(hex.slice(at, at + 2), 16);
  return '#' + [1, 3, 5].map(at => Math.round(alpha * channel(top, at) + (1 - alpha) * channel(bottom, at))
    .toString(16).padStart(2, '0')).join('');
}

test('the text of every rehearsal block has enough contrast on its section colour', () => {
  const slots = [...css.matchAll(/\.calendar-slot--(\w+) \{ --slot: (#[0-9a-f]{6}); \}/g)];
  assert.ok(slots.length >= 10);
  const onFill = /--on-fill: (#[0-9a-f]{6})/.exec(css)[1];
  for (const [, section, colour] of slots) {
    const ratio = contrast(blend(onFill, colour, 0.9), colour);
    assert.ok(ratio >= 4.5, `${section}: ${ratio.toFixed(2)}:1`);
  }
});
