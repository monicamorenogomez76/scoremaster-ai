// What a musician of a band sees (2026-12-02): the coming concerts of their bands, and in each work the parts of their
// instrument and the critical passages of those parts. The works are the director's: they are opened through the concert.
import { apiFetch, apiJson } from './api.js';
import { t } from './i18n.js';

export const loadMyConcerts = async () => (await apiJson('/me/concerts', {}, t('No se pudieron cargar tus conciertos.'))).concerts;

export async function musicianWorkFile(concertId, workId) {
  const response = await apiFetch('/me/concerts/' + encodeURIComponent(concertId) + '/works/' + encodeURIComponent(workId) + '/file');
  if (!response.ok) throw new Error(t('No se pudo abrir la obra.'));
  const name = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') || '')?.[1] || 'obra.musicxml';
  return new File([await response.blob()], name);
}

// What the passage viewer opens: a passage, its part at its measures; the whole part, every part of the musician.
export const passageItem = (work, passage) => ({ work_id: work.work_id, parts: [passage.part], measure_range: passage.measure_range,
  label: work.title + ' · ' + passage.part });
export const partItem = work => ({ work_id: work.work_id, parts: work.parts, measure_range: '1', label: work.title });

// «Lo tengo» (ready) and «me cuesta» (hard) on a passage of the musician's part (2026-12-02); the same button again unmarks it.
export const markPassage = (concertId, workId, passage, status) => apiJson(
  '/me/concerts/' + encodeURIComponent(concertId) + '/works/' + encodeURIComponent(workId) + '/marks',
  { method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ part: passage.part, measure_range: passage.measure_range, status }) },
  t('No se pudo guardar cómo llevas el pasaje.'));
export const nextStatus = (current, pressed) => (current === pressed ? null : pressed);
// The director: how the musicians of their bands are doing with the passages of the coming concerts.
export const loadBandProgress = async () => (await apiJson('/me/band-progress', {}, t('No se pudo cargar cómo llevan los músicos sus pasajes.'))).works;
