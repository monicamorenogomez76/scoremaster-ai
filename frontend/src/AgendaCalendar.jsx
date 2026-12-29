import React from 'react';
import { agendaCalendarLabel, agendaLanes, agendaSchedule, blockGroup, blockWorkText } from './rehearsals.js';
import { t } from './i18n.js';

// Coloured timeline of a saved agenda: each block as wide as its minutes, coloured by its type
// like the rehearsal plan; the work rehearsed in it is its main text (requested 2026-10-05).
// With onOpenBlock, the boxes of a work open its passage in the score. With lanes (Escenario, 2026-12-29) the
// blocks sit on a time axis with one lane per family; on a phone they stack in order, as before.
export function AgendaCalendar({ blocks, start, onOpenBlock, lanes = false }) {
  if (!blocks.length) return null;
  const layout = lanes ? agendaLanes(blocks, start) : null;
  const slots = layout ? layout.slots : agendaSchedule(blocks, start);
  const trackStyle = layout ? { gridTemplateColumns: `minmax(92px, max-content) repeat(${layout.total}, minmax(0, 1fr))` } : undefined;
  return <div className={'rehearsal-calendar agenda-calendar' + (layout ? ' agenda-calendar--lanes' : '')}>
    <div className="calendar-track" role="list" aria-label={t('Calendario de la agenda')} style={trackStyle}>
      {layout && layout.lanes.map((lane, index) => <span key={lane.family} className="agenda-lane-label" data-family={lane.family}
        aria-hidden="true" style={{ gridRow: index + 1 }}>{lane.label}</span>)}
      {slots.map((block, index) => {
        const description = [block.start + '–' + block.end, block.title || t('Bloque {number}', { number: index + 1 }), blockWorkText(block), block.minutes + ' min'].join(' · ');
        const style = layout ? { gridRow: block.lane, gridColumn: `${block.column + 1} / span ${block.span}` } : { flexGrow: block.share, flexBasis: 0 };
        return <div key={index} role="listitem" className={'calendar-slot calendar-slot--' + blockGroup(block)} style={style}
          data-family={layout ? layout.lanes[block.lane - 1].family : undefined}>
          {(() => {
            const content = <>
              <span className="calendar-time">{block.start} · {block.minutes} min</span>
              <span className="calendar-work">{block.work_title || t('Toda la banda')}</span>
              <span className="calendar-name">{agendaCalendarLabel(block)}</span>
            </>;
            return onOpenBlock && block.work_id
              ? <button type="button" className="calendar-block" aria-label={t('Abrir · {description}', { description })} title={description}
                  onClick={() => onOpenBlock({ ...block, label: block.title + ' · ' + block.work_title })}>{content}</button>
              : <div className="calendar-block" aria-label={description} title={description}>{content}</div>;
          })()}
        </div>;
      })}
    </div>
  </div>;
}
