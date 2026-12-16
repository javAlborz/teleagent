'use strict';

// Picker results are observations. They never enter the enrolled label set,
// a pending draft, recipient selection or the operation history.
const FILTERS = ['summary', 'all', 'attention', 'marked', 'working', 'waiting', 'unread'];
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
  else if (filter === 'marked') windows = windows.filter(w => bits.some(k => has(w,k)));
  else if (filter !== 'all') windows = windows.filter(w => filter === 'attention'
    ? has(w,'waiting') || has(w,'unread') : has(w,filter));
  // Keep the source order within each class, including across page boundaries.
  if (filter === 'attention') windows.sort((a,b) => Number(has(b,'waiting')) - Number(has(a,'waiting')));
  const query = {window_filter: filter, ...(args.tmux_group ? {tmux_group:args.tmux_group} : {}),
    ...(args.window_name ? {window_name:args.window_name} : {})};
  return {query, total, counts, unknown, windows};
}

function windowSpeech(result, previous, continuing) {
  const {query, total, counts, unknown, windows} = result;
  const key = JSON.stringify([query, windows]);
  const same = previous?.key === key;
  const offset = !same ? 0 : continuing === 'repeat' ? (previous.start || 0)
    : continuing ? previous.offset : 0;
  const shown = windows.slice(offset, offset + 5);
  const remaining = windows.length - offset - shown.length;
  let text;
  if (!total) text = 'No matching personal agent windows were found.';
  else if (query.window_filter === 'summary') {
    text = `Of ${total} agent windows, ${counts.waiting} need input, ${counts.working} show work in progress and ${counts.unread} have unread output.`;
  } else if (shown.length) {
    let heading = '';
    const descriptions = shown.map(w => {
      let prefix = '';
      if (query.window_filter === 'attention') {
        const next = w.panes.some(p => p.flags?.waiting) ? 'Waiting for input.' : 'Unread output.';
        if (next !== heading) prefix = next + ' ';
        heading = next;
      }
      const flags = w.panes.map(p => {
        const labels = p.flags ? bits.filter(k => p.flags[k]) : ['status unknown'];
        return p.agent + ' ' + (labels.join(' and ') || 'no marker');
      });
      return prefix + [w.name || 'Unnamed window', w.groups.slice(0,2).join(' and '), ...(w.split ? ['split'] : []),
        ...flags.slice(0,3), ...(flags.length > 3 ? [`and ${flags.length - 3} more panes`] : [])].join(', ');
    });
    const intro = query.window_filter === 'attention'
      ? 'Unread output alone does not show whether input is needed. ' : 'Tmux windows. ';
    text = intro + descriptions.join('. ') + '.';
  } else if (offset) text = 'There are no more windows in that list.';
  else text = {
    attention: 'No windows show waiting or unread markers.',
    marked: 'No windows show working, waiting or unread markers.',
    working: 'No windows show a working marker.',
    waiting: 'No windows show a waiting marker.',
    unread: 'No windows show an unread marker.',
  }[query.window_filter] || 'No windows show that marker.';
  if (unknown) text += ` Status is incomplete for ${unknown} of ${total} windows.`;
  if (remaining > 0) text += ` Say next windows for the remaining ${remaining}.`;
  if (continuing && previous && !same) text = 'The list changed. Starting again. ' + text;
  return {text, cursor:{key, start:offset, offset:offset + shown.length}};
}

// A follow-up carries only validated display filters, never a pane or recipient.
function windowPageRequest(text) {
  if (typeof text !== 'string' || /[\r\n]/.test(text)) return null;
  const words = text.trim().toLowerCase().replace(/[.?!]+$/, '').replace(/\s+/g,' ');
  if (/^(?:please )?(?:next|more|remaining|the rest)(?: windows)?$/.test(words)) return 'next';
  if (/^(?:please )?(?:repeat (?:that|those windows|this page)|say that again)$/.test(words)) return 'repeat';
  return null;
}

// These narrow corrections can only replace a decision with a display read
// or a fixed response. Never derive a delivery target from a display label.
function pickerTurn(text, route, afterWindow, prior) {
  if (!text || typeof text !== 'string' || /[\r\n]/.test(text)) return route;
  const raw = text.trim().replace(/[.?!]+$/, '').trim();
  const words = raw.toLowerCase().replace(/[.,;]+/g,' ').replace(/\s+/g,' ');
  const respond = response_text => ({action:'respond', response_text});
  if (/^(?:what (?:are|do) (?:the |those )?(?:tmux |window )(?:markers|symbols|flags|states)(?: mean)?|how many (?:tmux |window )(?:markers|states|flags) are there)$/.test(words) ||
      (afterWindow && /^(?:are there only (?:two|three|four|2|3|4) (?:states|markers)|what (?:are|is) the other (?:states?|markers?)|what does unread mean|does unread mean (?:done|finished))$/.test(words))) {
    return respond('There are three markers. A question mark means waiting for input, a spinner means working, and an exclamation mark means unread output. Unread does not prove completion. Clear means no markers. Unknown means status is unavailable.');
  }
  const show = (filter, scope) => ({action:'list_agent_windows',window_filter:filter,
    ...(scope?.tmux_group && label(scope.tmux_group) ? {tmux_group:scope.tmux_group} : {}),
    ...(scope?.window_name && label(scope.window_name) ? {window_name:scope.window_name} : {})});
  if (afterWindow && prior && FILTERS.includes(prior.window_filter)) {
    if (windowPageRequest(text)) return show(prior.window_filter,prior);
    const narrow = /^(?:and |what about |how about |only |just )(?:the )?(waiting|working|unread)(?: ones| windows| agents)?$/.exec(words);
    if (narrow) return show(narrow[1],prior);
    if (/^(?:start over|first page)$/.test(words)) return show(prior.window_filter,prior);
  }
  if (/^(?:what needs my attention|which (?:windows|agents) need (?:my )?attention|(?:list|show) waiting (?:and|or) unread windows)$/.test(words)) {
    return show('attention');
  }
  const direct = /^(?:which|what) (?:windows|agents) (?:are (?:still )?(working|waiting)(?: for (?:my )?input)?|have (unread) (?:replies|output))$/.exec(words);
  if (direct) return show(direct[1] || direct[2]);
  const list = /^(?:show|list)(?: me)? (?:the )?(working|waiting|unread) (?:windows|agents)$/.exec(words);
  if (list) return show(list[1]);
  if (afterWindow && /^(?:(?:ok(?:ay)?|great|thanks?|yes|right|good|correct|perfect) ){0,3}(?:(?:those|they) are (?:actually )?(?:working|waiting|unread)(?: (?:yes|right|thanks))?|(?:ok(?:ay)?|great|thanks?|yes|right|good|correct|perfect))$/.test(words)) {
    return respond('Got it.');
  }
  if (/^(?:please )?(?:call|phone|ring) me(?: back)? (?:when|once) (?:it is |it['’]s |they are |the task is )?(?:done|finished|complete)$/.test(words)) {
    return respond('I can read a tracked reply during this call. I cannot place a callback for a personal session. You can dial 77 to resume.');
  }
  if (/^(?:please )?read (?:me )?(?:the |my )?(?:latest |last )?unread (?:reply|message|output)$/.test(words)) {
    return respond('An unread marker identifies a window. Which enrolled session should I read from?');
  }
  const named = /^(?:is there|do (?:we|i|you) have) (?:an? )?(?:agent )?session (?:called|named) (.{1,80})$/i.exec(raw);
  if (named && label(named[1]) && !/\b(?:or|and|in|with|from)\b/i.test(named[1])) {
    return {action:'list_owner_sessions', session_label:named[1]};
  }
  if (/^(?:what|which) (?:agent |tmux )?(?:agents|windows|sessions) (?:are |show )?(?:currently )?working (?:and |or )?waiting (?:and |or )?(?:have |with )?unread(?: replies| messages| output)?$/.test(words)) {
    return {action:'list_agent_windows',window_filter:'marked'};
  }
  return route;
}

module.exports = {FILTERS, windowQuery, windowSpeech, pickerTurn, windowPageRequest};
