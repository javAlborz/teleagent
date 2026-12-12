'use strict';

// Picker results are observations. They never enter the enrolled label set,
// a pending draft, recipient selection or the operation history.
const FILTERS = ['summary', 'all', 'attention', 'working', 'waiting', 'unread'];
const label = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}$/.test(value);
const normalize = value => value.toLowerCase().replace(/\s+/g, '');
const bits = ['waiting', 'working', 'unread'];
const fail = () => { throw Object.assign(new Error('Window status unavailable'), {code: 'OWNER_WINDOWS_UNAVAILABLE'}); };

function windowQuery(raw, args, now = Date.now()) {
  const filter = args.window_filter ?? (args.window_name ? 'all' : 'summary');
  if (!FILTERS.includes(filter) || Object.keys(args).some(k => !['window_filter','tmux_group','window_name'].includes(k)) ||
      [args.tmux_group, args.window_name].some(v => v !== undefined && !label(v))) fail();
  const age = now - Date.parse(raw?.observedAt);
  if (!Number.isFinite(age) || age < 0 || age > 20000 || !Array.isArray(raw?.windows) || raw.windows.length > 128) fail();
  let paneCount = 0;
  let windows = raw.windows.map(w => {
    if (!w || (w.name !== null && !label(w.name)) || !Array.isArray(w.groups) || !w.groups.length ||
        w.groups.length > 128 || !w.groups.every(label) || !Array.isArray(w.panes) || !w.panes.length ||
        typeof w.split !== 'boolean' || (paneCount += w.panes.length) > 128) fail();
    const panes = w.panes.map(p => {
      if (!['codex','claude','pi'].includes(p?.agent) ||
          (p.flags !== null && bits.some(k => typeof p.flags?.[k] !== 'boolean'))) fail();
      return {agent: p.agent, flags: p.flags && Object.fromEntries(bits.map(k => [k,p.flags[k]]))};
    });
    return {name: w.name, groups: [...new Set(w.groups)], split: w.split, panes};
  });
  for (const [field, value] of [['groups',args.tmux_group], ['name',args.window_name]]) {
    if (!value) continue;
    const matches = windows.filter(w => [w[field]].flat().some(item => item && normalize(item) === normalize(value)));
    if (field === 'name' && matches.length > 1) fail();
    if (field === 'groups' && new Set(matches.flatMap(w => w.groups).filter(item =>
      normalize(item) === normalize(value))).size > 1) fail();
    windows = matches;
  }
  const has = (w, key) => w.panes.some(p => p.flags?.[key]);
  const unknown = windows.filter(w => w.panes.some(p => !p.flags)).length;
  const counts = Object.fromEntries(bits.map(k => [k,windows.filter(w => has(w,k)).length]));
  const total = windows.length;
  if (filter === 'summary') windows = [];
  else if (filter !== 'all') windows = windows.filter(w => filter === 'attention'
    ? has(w,'waiting') || has(w,'unread') : has(w,filter));
  const query = {window_filter: filter, ...(args.tmux_group ? {tmux_group:args.tmux_group} : {}),
    ...(args.window_name ? {window_name:args.window_name} : {})};
  return {query, total, counts, unknown, windows};
}

function windowSpeech(result, previous, continuing) {
  const {query, total, counts, unknown, windows} = result;
  const key = JSON.stringify([query, windows]);
  const offset = continuing && previous?.key === key ? previous.offset : 0;
  const shown = windows.slice(offset, offset + 5);
  const remaining = windows.length - offset - shown.length;
  let text;
  if (!total) text = 'No matching personal agent windows were found.';
  else if (query.window_filter === 'summary') {
    text = `Of ${total} agent windows, ${counts.waiting} need input, ${counts.working} show work in progress and ${counts.unread} have unread output.`;
  } else if (shown.length) {
    const descriptions = shown.map(w => {
      const flags = w.panes.map(p => {
        const labels = p.flags ? bits.filter(k => p.flags[k]) : ['status unknown'];
        return p.agent + ' ' + (labels.join(' and ') || 'no marker');
      });
      return [w.name || 'Unnamed window', w.groups.slice(0,2).join(' and '), ...(w.split ? ['split'] : []),
        ...flags.slice(0,3), ...(flags.length > 3 ? [`and ${flags.length - 3} more panes`] : [])].join(', ');
    });
    text = 'Tmux windows. ' + descriptions.join('. ') + '.';
  } else text = offset ? 'There are no more windows in that list.' : 'No windows show that marker.';
  if (unknown) text += ` Status is incomplete for ${unknown} of ${total} windows.`;
  if (remaining > 0) text += ` Say next windows for the remaining ${remaining}.`;
  return {text, cursor:{key, offset:offset + shown.length}};
}

module.exports = {FILTERS, windowQuery, windowSpeech};
