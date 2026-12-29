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

// The texts of one work with its movements: a musician sees the works of a concert one after another.
export function withMovementsOf(list, show) {
  const before = movements;
  setMovements(list);
  try { return show(); } finally { movements = before; }
}

// The score drawn by OpenSheetMusicDisplay shows the number printed, as the paper does: in a work in movements the MusicXML
// writes it in each measure's text (MusicXML 4.0), from 1 again in each movement. Its measures keep the count of the work
// (MeasureNumberXML), by which the viewer finds them; only the number drawn changes.
export function printMeasureNumbers(display, xml) {
  const firstPart = String(xml || '').split(/<part\b/)[1] || '';
  const printed = new Map();
  for (const [tag] of firstPart.matchAll(/<measure\b[^>]*>/g)) {
    const number = tag.match(/\snumber="(\d+)"/), text = tag.match(/\stext="(\d+)"/);
    if (number && text) printed.set(Number(number[1]), Number(text[1]));
  }
  if (!printed.size) return;
  for (const measure of display?.Sheet?.SourceMeasures || []) {
    const found = printed.get(Number(measure.MeasureNumberXML));
    if (found !== undefined) measure.getPrintedMeasureNumber = () => found;
  }
}
