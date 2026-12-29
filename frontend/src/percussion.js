// Who plays each percussion paper of the open work (2026-12-29): the percussion papers grouped per player. A paper for two
// is shared out between them; one percussionist may play two papers that never sound at once. What the score does not say
// for sure is a doubt for the director: two instruments at once, a change of instrument with little time.
import { t } from './i18n.js';

const list = items => (items.length < 2 ? items.join('') : t('{first} y {last}', { first: items.slice(0, -1).join(', '), last: items.at(-1) }));
const who = numbers => (numbers.length === 1
  ? t('Percusionista {number}', { number: numbers[0] })
  : t('Percusionistas {numbers}', { numbers: list(numbers.map(String)) }));
const silence = seconds => (seconds > 0 ? t('con {seconds} s de silencio', { seconds }) : t('casi sin silencio'));

export function percussionDistribution(distribution, name = part => part) {
  if (!distribution?.groups?.length) return null;
  const rows = distribution.groups.map(group => ({
    who: who(group.players), parts: list(group.parts.map(name)),
    note: group.shared ? (group.players.length === 2 ? t('Se reparten los instrumentos entre los dos.') : t('Se reparten los instrumentos entre ellos.'))
      : group.one_for_two ? t('Faltan percusionistas: lo toca uno solo si cada instrumento va con una mano.') : '' }));
  const doubts = [
    ...(distribution.papers || []).filter(paper => !paper.sure).map(paper => t(
      '{part}: coinciden dos instrumentos en los compases {measures}. Si cada uno se toca con una mano, puede tocarlo un solo percusionista.',
      { part: name(paper.part), measures: paper.together.join(', ') })),
    ...distribution.groups.flatMap(group => group.changes.map(change => t(
      '{who}: pasa de {from} a {to} en el compás {measure} {silence}. Comprueba si le da tiempo a cambiar.',
      { who: who(group.players), from: name(change.from_part), to: name(change.to_part), measure: change.measure, silence: silence(change.seconds) })))];
  const missing = distribution.missing > 0 ? (distribution.missing === 1
    ? t('Falta 1 percusionista para tocar todos los papeles.')
    : t('Faltan {count} percusionistas para tocar todos los papeles.', { count: distribution.missing })) : '';
  const free = distribution.free?.length ? t('Sin papel en esta obra: {who}.', { who: who(distribution.free).toLowerCase() }) : '';
  return { rows, doubts, missing, free };
}

export function musicianPercussionNotes(percussion, name = part => part) {
  if (!percussion) return [];
  if (percussion.free) return [t('No tienes papel de percusión en esta obra.')];
  const shares = percussion.shares_with.length ? [percussion.shares_with.length === 1
    ? t('Compartes este papel con el percusionista {number}: repartid los instrumentos entre vosotros.', { number: percussion.shares_with[0] })
    : t('Compartes este papel con los percusionistas {numbers}: repartid los instrumentos entre vosotros.', { numbers: list(percussion.shares_with.map(String)) })] : [];
  return [...shares, ...percussion.changes.map(change => t(
    'Pasas de {from} a {to} en el compás {measure} {silence}: habla con el director si no te da tiempo a cambiar.',
    { from: name(change.from_part), to: name(change.to_part), measure: change.measure, silence: silence(change.seconds) }))];
}
