// A work in movements (2026-12-29, «Three Movements for an Imaginary City»): each movement numbers its measures from 1
// again. ScoreMaster counts the work on (1 to 310) and shows the number printed with its movement: «II, c. 12». A work of
// one movement shows its measures as before.
let movements = [];

export function setMovements(list) {
  movements = Array.isArray(list) && list.length > 1 ? [...list].sort((a, b) => a.first - b.first) : [];
}

export const hasMovements = () => movements.length > 0;

function movementOf(number) {
  return movements.reduce((found, movement) => (movement.first <= number ? movement : found), movements[0]);
}

const NUMBER = String.raw`\d+(?:\s*[–-]\s*\d+)?`;
const SEPARATOR = String.raw`(?:,\s*|\s+al\s+|\s+to\s+)`;
const WORD = String.raw`cc\.|c\.|mm\.|m\.|compases|compás|measures|measure`;
const MEASURES = new RegExp(String.raw`(^|[\s(])(${WORD})\s+(${NUMBER}(?:${SEPARATOR}${NUMBER})*)`, 'g');

// The measures named in a text, with their movement: «c. 149» is «II, c. 12», «cc. 130–140» is «cc. I, 130–II, 3».
export function withMovements(text) {
  if (!movements.length) return text;
  return text.replace(MEASURES, (whole, before, word, list) => {
    const numbers = (list.match(/\d+/g) || []).map(Number);
    const found = numbers.map(movementOf);
    const printed = number => number - movementOf(number).first + 1;
    if (found.every(movement => movement === found[0])) {
      return `${before}${found[0].label}, ${word} ${list.replace(/\d+/g, value => String(printed(Number(value))))}`;
    }
    return `${before}${word} ${list.replace(/\d+/g, value => `${movementOf(Number(value)).label}, ${printed(Number(value))}`)}`;
  });
}
