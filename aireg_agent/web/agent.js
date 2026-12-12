const byId = id => document.getElementById(id);
const form = byId('scenario');
const output = byId('result');
const status = byId('result-status');
const roleNames = {
  provider: 'We build or supply it', deployer: 'We use it', unknown: 'I’m not sure',
};
const officialHosts = {
  EU: ['eur-lex.europa.eu', 'publications.europa.eu'],
  US: ['www.govinfo.gov', 'www.ecfr.gov', 'doi.org', 'nvlpubs.nist.gov', 'www.nist.gov'],
  GB: ['www.legislation.gov.uk', 'legislation.gov.uk'],
  SG: ['sso.agc.gov.sg'], INTL: ['rm.coe.int', 'www.coe.int', 'coe.int'],
  CN: ['www.cac.gov.cn', 'cac.gov.cn', 'flk.npc.gov.cn'], JP: ['www.ppc.go.jp', 'ppc.go.jp', 'laws.e-gov.go.jp'],
  AE: ['uaelegislation.gov.ae'], AU: ['www.oaic.gov.au', 'oaic.gov.au', 'www.legislation.gov.au'],
  SA: ['dgp.sdaia.gov.sa', 'sdaia.gov.sa'], IN: ['www.meity.gov.in', 'meity.gov.in'],
};
const scenarioPlaceholder = 'Describe what your AI does, who uses it, and where it will operate.';
const examples = {
  finance: 'I’m building an AI app that helps people in the UK manage their spending. What regulations should I check?',
  hiring: 'We use an AI tool to screen job applications in Germany. Which rules may apply to our company?',
  support: 'Our US support team uses AI to answer customers. What privacy and disclosure requirements should we review?',
};
const stages = {
  product_read: 'Read the product page', product_unavailable: 'Record unavailable product details',
  product_reviewed: 'Record the product details you confirmed',
  run_started: 'Start research', scope_checked: 'Check scope', questions_planned: 'Plan questions',
  clarification_requested: 'Ask for one missing fact', clarification_received: 'Receive the clarification',
  role_resolved: 'Record the reported role', tool_allowed: 'Read official Index evidence',
  tool_denied: 'Stop an out-of-scope evidence request', tool_failed: 'Record unavailable evidence',
  coverage_reviewed: 'Check evidence coverage', synthesis_verified: 'Verify the cited brief',
  run_finished: 'Finish research', run_cancelled: 'Cancel research',
};
const outcomes = {
  reconnecting: 'Reconnecting to your research…',
  prepared: 'Research is reserved while the run starts.',
  running: 'Research is running.',
  awaiting_clarification: 'Research is paused for a clarification.',
  completed: 'Cited research brief ready.',
  partial: 'Partial result. Some research questions remain open.',
  cancelled: 'Research was cancelled.',
};
const maxResearchQuestions = 5;
const monthlyNotice = 'AI-written explanations are paused because we’ve reached this month’s budget. You can still read the official sources and download the report.';
const modelNotices = {
  model_monthly_limit: monthlyNotice,
  model_budget_limit: 'AI-written explanations are paused because we’ve reached our spending limit. The official sources are still available.',
  model_request_limit: 'Too many requests for AI-written explanations right now. You can still use the official sources below.',
};
const inProgress = new Set(['prepared', 'running', 'reconnecting']);
const problems = {
  403: 'This session cannot access that operation.',
  409: 'The research request was interrupted. You can retry it here.',
  422: 'Check the scenario fields and try again.',
  429: 'We’ve reached our request limit. Try again in a little while.',
  503: 'Live research is temporarily unavailable. You can still explore a recorded example.',
};
let replays = [];
let signedIn = false;
let liveEnabled = false;
let publicAccess = false;
let expandedCorpus = false;
let sessionLoaded = false;
let sessionRequest;
let progressTimer;
let progressMessage;
let selectedScope;
let lastScenario;
let followUpDraft;
let pendingQuestion;
let checkingScope = false;
let active;
let researchQuestions = chatQuestionCount();
let lockedRetrieval = savedRetrieval();
let timer;

function setStatus(text, working = false) {
  if (working && progressMessage === text) return;
  clearTimeout(progressTimer);
  progressMessage = working ? text : undefined;
  status.toggleAttribute('data-working', working);
  if (status.textContent !== text) status.textContent = text;
  if (working) {
    progressTimer = setTimeout(() => {
      status.textContent = 'Still working…';
    }, 12_000);
  }
}

function progressText(run) {
  if (run.cancelling) return 'Requesting cancellation…';
  if (run.status === 'reconnecting') return 'Reconnecting to your research…';
  if ([...run.events.values()].some(type => type === 'tool_allowed' || type === 'coverage_reviewed')) {
    return 'Reviewing the evidence…';
  }
  return 'Checking the Source Index…';
}

function el(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function action(text, onClick, style = 'secondary') {
  const item = el('button', text, style);
  item.type = 'button';
  item.addEventListener('click', onClick);
  return item;
}

function retryButton(retry, retryAt) {
  const button = action('Retry interrupted request', retry);
  button.dataset.action = 'retry';
  const wait = retryAt - Date.now();
  if (wait > 0) {
    button.disabled = true;
    setTimeout(() => { button.disabled = false; }, wait);
  }
  return button;
}

function box(title, text) {
  const item = el('div', undefined, 'research-box');
  item.append(el('h3', title));
  if (text) item.append(el('p', text));
  return item;
}

const expandedReuseTerms = Object.freeze({
  'eu-dora-32022r2554-oj-en': 'https://eur-lex.europa.eu/content/legal-notice/legal-notice.html',
  'eu-ccd2-32023l2225-oj-en': 'https://eur-lex.europa.eu/content/legal-notice/legal-notice.html',
  'eu-eecc-32018l1972-oj-en': 'https://eur-lex.europa.eu/content/legal-notice/legal-notice.html',
  'eu-crd-02011l0083-20260927-en': 'https://creativecommons.org/licenses/by/4.0/',
  'uk-dmcca-2024-enacted': 'https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/',
  'uk-pecr-20261210': 'https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/',
  'uk-fsma-s19-20261210': 'https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/',
  'au-apra-cps230-2026': 'https://www.legislation.gov.au/terms-of-use',
  'au-electronic-transactions-act-20251205': 'https://www.legislation.gov.au/terms-of-use',
  'au-telecommunications-act-vol2-20261027': 'https://www.legislation.gov.au/terms-of-use',
  'au-spam-act-20160310': 'https://www.legislation.gov.au/terms-of-use',
  'au-consumer-law-20261027': 'https://www.legislation.gov.au/terms-of-use',
  'eu-ai-act-02024r1689-20260727-en': 'https://creativecommons.org/licenses/by/4.0/',
  'uk-dpa-2018-enacted': 'https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/',
  'uk-duaa-2025-enacted': 'https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/',
  'intl-coe-ai-convention-225-2024': 'https://www.coe.int/en/web/portal/copyright-licensing-permissions',
  'au-oaic-app11-guidance-2025': 'https://creativecommons.org/licenses/by/4.0/',
  'nist-ai-rmf-1-0-2023': 'https://www.nist.gov/open/license',
});

function cite(citations, target, label = 'Official source', compact = false) {
  for (const citation of citations ?? []) {
    let url;
    try { url = new URL(citation.url); } catch { continue; }
    const hosts = citation.sourceId ? officialHosts[citation.jurisdiction] : ['eur-lex.europa.eu'];
    if (url.protocol !== 'https:' || url.username || url.password || url.port || !hosts?.includes(url.hostname)) continue;
    const card = el('div', undefined, 'source');
    const locator = citation.provision?.replace(/^art_/, 'Article ').replace(/^sec_/, 'Section ').replace(/^anx_/, 'Annex ').replace(/^para_/, 'Paragraph ')
      .replace(/^rct_/, 'Recital ')
      .replace(/^cfr_(\d+)_(\d+)_(\d+[a-z]?)$/, '$1 CFR § $2.$3');
    const name = compact ? citation.sourceTitle || label : label;
    const link = el('a', name + (locator ? ' · ' + locator : ''));
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    if (compact) {
      card.append(link);
      if (['regulator_guidance', 'voluntary_framework'].includes(citation.authority)) {
        card.append(el('small', citation.authority.replaceAll('_', ' ')));
      }
      target.append(card);
      continue;
    }
    if (citation.quote || citation.text) {
      card.append(el('blockquote', citation.quote || citation.text));
    }
    card.append(link);
    if (citation.sourceTitle) card.append(el('small', citation.sourceTitle));
    if (citation.entity?.name) card.append(el('small', citation.entity.name));
    if (citation.edition ?? citation.version) {
      card.append(el('small', citation.edition ?? citation.version));
    }
    if (citation.authority) {
      card.append(el('small', citation.authority.replaceAll('_', ' ') +
        (citation.snapshotDate ? ' · Snapshot ' + citation.snapshotDate : '')));
    }
    if (citation.translationStatus) card.append(el('small', 'Translation · ' + citation.translationStatus.replaceAll('_', ' ')));
    if (citation.quoteNotice) card.append(el('small', citation.quoteNotice));
    const singapore = citation.sourceId === 'sg-pdpa-2012-2026-10-16' &&
      citation.reuseTermsUrl === 'https://sso.agc.gov.sg/Terms-of-Use' &&
      citation.latestSourceUrl === 'https://sso.agc.gov.sg/Act/PDPA2012';
    const reuseTerms = Object.hasOwn(expandedReuseTerms, citation.sourceId) &&
      citation.reuseTermsUrl === expandedReuseTerms[citation.sourceId];
    if (citation.reuseNotice && (singapore || reuseTerms)) {
      card.append(el('small', citation.reuseNotice));
      const related = [['Reuse terms', citation.reuseTermsUrl]];
      if (singapore) related.push(['Latest official text', citation.latestSourceUrl]);
      for (const [name, address] of related) {
        const terms = el('a', name, 'small');
        terms.href = address;
        terms.target = '_blank';
        terms.rel = 'noopener noreferrer';
        card.append(terms);
      }
    }
    target.append(card);
  }
}

const sourceKey = source => source.url + '#' + (source.provision ?? '');

function renderLeads(summary, findings, historical) {
  const leads = el('section', undefined, 'finding brief-leads');
  leads.append(el('h3', 'What to check first'));
  const seen = new Set();
  let followUp;
  let takeaway;
  for (const entry of [...summary, ...findings]) {
    const sources = entry.sources ?? entry.citations ?? [];
    const refs = Array.isArray(entry.evidenceRefs)
      ? entry.evidenceRefs.map(index => sources[index]).filter(Boolean) : sources;
    const links = el('div', undefined, 'brief-citations');
    cite([...new Map(refs.map(source => [sourceKey(source), source])).values()], links, 'Official source', true);
    const keys = [...links.querySelectorAll('a')].map(link => link.href + ' ' + link.textContent);
    if (!keys.length || keys.every(key => seen.has(key))) continue;
    const card = el('div', undefined, 'brief-point');
    const explanation = entry.lead ?? entry.commentary ?? (summary.includes(entry) ? entry.text : undefined);
    card.append(links);
    if (!takeaway && leads.children.length === 1) takeaway = explanation;
    else if (explanation) card.append(el('p', explanation));
    leads.append(card);
    keys.forEach(key => seen.add(key));
    followUp ??= entry.followUp;
    if (leads.children.length === 4) break;
  }
  if (!seen.size) return {};
  if (historical) leads.append(el('p', 'These links show dated versions of the rules. Check which version applies to you.', 'small'));
  return { leads, followUp, takeaway };
}

const productFields = {
  activity: 'What it does', users: 'Who uses it', decision: 'Decisions it supports', data: 'Data it uses',
};

function productPanel(context, reviewing = false) {
  const section = el('section', undefined, 'finding brief-product');
  section.append(el('h3', reviewing ? 'Review product details' : 'What we know about your product or service'));
  if (context.facts?.length) {
    section.append(el('p', reviewing ? 'The product page reports these details. Confirm them or describe the product in your own words.'
      : context.url ? 'Reported on the product page and confirmed by you.' : 'Product details you confirmed.'));
    const list = el('ul');
    for (const fact of context.facts) {
      if (productFields[fact.field]) list.append(el('li', productFields[fact.field] + ' — ' + fact.text));
    }
    section.append(list);
  } else {
    section.append(el('p', reviewing ? 'I couldn’t use that page. Describe what the product does below or continue with your original question.'
      : context.status === 'unavailable' ? 'We couldn’t confirm product details from the page. The brief uses your original question.'
        : 'You continued with your original question without adding product details.'));
  }
  if (context.url) {
    let url;
    try { url = new URL(context.url); } catch { return section; }
    if (url.protocol === 'https:' && !url.username && !url.password && !url.port && !url.search) {
      const source = el('p', undefined, 'source');
      const link = el('a', 'Product page · ' + url.hostname);
      link.href = url.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      source.append(link);
      if (context.readOn) source.append(el('small', 'Read ' + context.readOn));
      section.append(source);
    }
  }
  return section;
}

function renderBrief(brief, target = output, asOf) {
  if (!brief) return;
  const findings = brief.navigation?.findings ?? brief.findings ?? brief.claims ?? [];
  const gaps = brief.navigation?.gaps ?? [];
  const suppliedOverview = brief.navigation?.overview ?? brief.overview;
  const overview = suppliedOverview?.startsWith('Start with the historical reading leads')
    ? 'The links below show which parts of the rules are worth checking.' : suppliedOverview;
  const details = el('details', undefined, 'brief-reasoning');
  details.append(el('summary', 'Show the reasoning'));
  const narrative = el('article', undefined, 'finding brief-narrative');
  const evidence = el('section', undefined, 'finding brief-evidence');
  evidence.append(el('h3', 'Relevant sources and sections'));
  const historical = brief.navigation?.historicalEvidenceOnly;
  const summary = brief.navigation?.researchSummary ?? [];
  const openingLead = brief.navigation?.openingLead;
  const { leads, followUp, takeaway } = renderLeads(
    openingLead ? [openingLead, ...summary] : summary, findings, historical);
  const intro = el('section', undefined, 'finding brief-tldr');
  intro.append(el('h3', 'TL;DR'));
  const firstCitation = leads?.querySelector('a')?.textContent;
  const headline = leads && historical && brief.navigation.mode === 'template' && !openingLead
    ? 'Start with ' + firstCitation + '. Compare the activities it covers with what your system does and who it affects.'
    : takeaway ?? (leads
      ? 'Use the linked provisions to check whether the rules cover what your system does and who it affects.'
      : gaps[0]?.nextStep ?? brief.openIssues?.[0] ?? 'We did not find an official source that answers this question.');
  const direction = leads
    ? [
        followUp ? 'One question could change the assessment. ' + followUp : '',
        gaps.length || brief.openIssues?.length
          ? 'Open the official provisions under What to check first and review the gaps under What to check next.'
          : 'See What to check first for official links and the reasoning below for next steps.',
      ].filter(Boolean).join(' ')
    : '';
  intro.append(el('p', direction ? headline + ' ' + direction : headline));
  target.append(intro);
  if (brief.navigation?.productContext) target.append(productPanel(brief.navigation.productContext));
  const understanding = brief.navigation?.scenarioUnderstanding;
  if (understanding) target.append(el('p', understanding, 'brief-understanding'));
  narrative.append(el('h3', 'Summary'));
  if (asOf) narrative.append(el('p', 'Research date · ' + asOf, 'small brief-date'));
  if (summary.length) {
    for (const paragraph of summary) {
      narrative.append(el('p', paragraph.text));
      const references = el('div', undefined, 'summary-sources brief-citations');
      cite([...new Map(paragraph.sources.map(source => [sourceKey(source), source])).values()],
        references, 'Official source', true);
      narrative.append(references);
    }
  } else if (overview) {
    narrative.append(el('p', overview, 'brief-overview'));
  } else if (!findings.length) {
    narrative.append(el('p', 'We did not find an official source that answers this question.'));
  }
  for (const finding of findings) {
    const section = el('section', undefined, 'brief-point');
    const text = finding.commentary ?? finding.finding ?? finding.text;
    const accepted = finding.sources ?? finding.citations ?? [];
    const sources = Array.isArray(finding.evidenceRefs)
      ? finding.evidenceRefs.map(index => accepted[index]).filter(Boolean) : accepted;
    const sourcePanel = el('div', undefined, 'brief-citations');
    if (finding.title) section.append(el('h4', finding.title));
    if (finding.question) section.append(el('p', finding.question, 'small reported-question'));
    if (brief.navigation?.mode === 'mixed') {
      section.append(el('p', finding.commentaryMode === 'model'
        ? 'Checked model commentary' : 'Server-written reading guidance', 'small'));
    }
    section.append(el('p', text));
    if (!summary.length || finding.commentaryMode === 'template') narrative.append(section);
    const sourceGroup = el('section', undefined, 'brief-point');
    if (finding.title) sourceGroup.append(el('h4', finding.title));
    for (const source of sources) {
      cite([{ ...source, text: undefined, quote: undefined }], sourcePanel);
    }
    if (sourcePanel.childElementCount) sourceGroup.append(sourcePanel);
    const quotes = el('details', undefined, 'brief-quotes');
    quotes.append(el('summary', 'Read the official wording'));
    cite(sources.filter(source => source.quote || source.text), quotes);
    if (quotes.childElementCount > 1) sourceGroup.append(quotes);
    if (sourcePanel.childElementCount || quotes.childElementCount > 1) evidence.append(sourceGroup);
    if (historical) {
      const cited = new Set(sources.map(sourceKey));
      const further = [...new Map(accepted.filter(source => !cited.has(sourceKey(source)))
        .map(source => [sourceKey(source), source])).values()];
      const links = el('div', undefined, 'brief-citations');
      cite(further, links, 'Official source', true);
      if (links.childElementCount) {
        const group = el('section', undefined, 'brief-point');
        group.append(el('h4', 'Other passages the search found'), links);
        evidence.append(group);
      }
    }
  }
  if (historical && brief.navigation.mode === 'template' && findings.length) {
    narrative.append(el('p', 'This brief uses server-written reading guidance.', 'small'));
  }
  if (historical && brief.navigation.limits) narrative.append(el('p', brief.navigation.limits, 'small'));
  if (leads) {
    target.append(leads);
    if (historical) leads.append(el('p', 'These are starting points from the Source Index. Other rules or guidance may also apply.', 'small'));
  }
  details.append(narrative);
  if (evidence.childElementCount > 1) details.append(evidence);
  const next = el('ul', undefined, 'brief-checks');
  const checks = new Set(findings.map(finding => finding.nextStep).filter(Boolean));
  for (const text of checks) next.append(el('li', text));
  for (const gap of gaps) {
    const item = el('li', gap.title ? gap.title + ' · ' + gap.nextStep : gap.nextStep);
    if (gap.question) item.append(el('p', gap.question, 'small reported-question'));
    if (gap.missingLocators?.length) {
      item.append(el('p', 'Missing provisions · ' + gap.missingLocators.map(locator =>
        locator.replace(/^art_/, 'Article ').replace(/^sec_/, 'Section ')).join(', '), 'small'));
    }
    cite(gap.readingLeads, item, 'Reading lead');
    next.append(item);
    checks.add(gap.nextStep);
  }
  for (const issue of brief.openIssues ?? []) {
    if (!checks.has(issue)) next.append(el('li', issue));
  }
  if (next.childElementCount) {
    const section = box('What to check next');
    section.append(next);
    (gaps.length || brief.openIssues?.length || !leads ? target : details).append(section);
  }
  if (brief.assumptions?.length) {
    const facts = el('details', undefined, 'brief-assumptions');
    facts.append(el('summary', 'Facts and assumptions'));
    const list = el('ul');
    for (const assumption of brief.assumptions) list.append(el('li', assumption));
    facts.append(list);
    details.append(facts);
  }
  target.append(details);
  return followUp;
}

function setReplay(id) {
  const replay = replays.find(item => item.id === id);
  if (!replay || researchBusy() || active?.status === 'awaiting_clarification') return;
  resetConversation();
  markSuggestion(id);
  renderReplay(replay);
  byId('research-title').focus();
}

function markSuggestion(id) {
  for (const button of document.querySelectorAll('[data-starter]')) {
    button.setAttribute('aria-pressed', String(button.dataset.starter === id));
  }
}

function renderReplay(replay) {
  byId('research').hidden = false;
  byId('research-title').textContent = 'Research brief';
  byId('mode').textContent = replay.label;
  output.replaceChildren();
  setStatus(replay.scenario.question);
  output.append(el('p', 'European Union · As of ' + replay.scenario.asOf, 'small replay-date'));
  renderBrief(replay.brief);
  const history = el('details', undefined, 'run-history');
  history.append(el('summary', 'How the Agent researched this'));
  const timeline = el('ol', undefined, 'timeline');
  for (const stage of replay.stages) {
    const item = el('li', stage.label);
    if (stage.type === 'clarification') {
      item.append(el('div', stage.prompt, 'small'), el('div', 'Recorded answer · ' + roleNames[stage.recordedAnswer], 'small'));
    }
    timeline.append(item);
  }
  history.append(timeline);
  output.append(history);
}

function sessionState(state) {
  signedIn = state.signedIn;
  liveEnabled = state.enabled;
  publicAccess = state.publicAccess === true;
  expandedCorpus = state.expandedCorpus === true;
  byId('market-context').hidden = !signedIn || !expandedCorpus;
  byId('research-context').hidden = !signedIn;
  byId('product-link').hidden = !signedIn || !expandedCorpus;
  syncRetrieval();
  byId('tester-access').hidden = !liveEnabled || publicAccess;
  byId('sign-in').hidden = !liveEnabled || signedIn || publicAccess;
  byId('sign-out').hidden = !signedIn || publicAccess;
  byId('session-note').textContent = signedIn
    ? 'The Agent will ask if it needs more information.'
    : publicAccess ? 'Send a message to reconnect to live research.'
      : liveEnabled ? 'Sign in with an approved tester pass to start research.'
      : 'Live research is paused. You can explore the recorded examples or browse the Source Index.';
}

function connectSession() {
  if (!sessionRequest) {
    sessionRequest = request('/api/demo-session', { cache: 'no-store' })
      .then(state => {
        sessionState(state);
        sessionLoaded = true;
      })
      .finally(() => { sessionRequest = undefined; });
  }
  return sessionRequest;
}

function showSessionError(error) {
  byId('session-note').textContent = error.code === 429 ? message(error) : problems[503];
}

async function request(path, { method = 'GET', body, key, cache } = {}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (key) headers['Idempotency-Key'] = key;
  const response = await fetch(path, { method, headers, cache, credentials: 'same-origin',
    body: body === undefined ? undefined : JSON.stringify(body) });
  if (!response.ok) {
    if (response.status === 401 && signedIn) {
      sessionState({ enabled: liveEnabled, signedIn: false, publicAccess, expandedCorpus });
    }
    const expired = publicAccess ? 'The research session has expired. Send a message to reconnect.'
      : 'The demo session has expired. Sign in again to reconnect.';
    const error = new Error(response.status === 401 ? expired
      : problems[response.status] ?? 'The request could not be completed.');
    error.code = response.status;
    const retryAfter = response.headers.get('Retry-After');
    const seconds = Number(retryAfter);
    error.retry = Math.min(86400, Math.max(0, Number.isFinite(seconds) ? seconds
      : Math.ceil((Date.parse(retryAfter) - Date.now()) / 1000) || 0));
    error.limit = response.headers.get('X-Agent-Limit');
    error.runUnavailable = response.headers.get('X-Agent-Run-Unavailable') === '1';
    throw error;
  }
  return response.json();
}

function message(error) {
  if (error.code !== 429) return error.message;
  const limits = {
    research_hour: 'This hour’s research limit has been reached.',
    research_day: 'Today’s research limit has been reached.',
    busy: 'We’re handling too many requests right now.',
    active_run: 'Finish or cancel an open search before starting another.',
  };
  const limit = limits[error.limit] ?? 'We’ve reached our request limit.';
  if (!error.retry) return limit + ' Try again in a little while.';
  const [amount, unit] = error.retry < 60 ? [error.retry, 'second']
    : error.retry < 3600 ? [Math.ceil(error.retry / 60), 'minute'] : [Math.ceil(error.retry / 3600), 'hour'];
  const wait = amount + ' ' + unit + (amount === 1 ? '' : 's');
  return limit + ' Try again in ' + (error.retry < 60 ? '' : 'about ') + wait + '.';
}

function chatQuestionCount(value) {
  const key = 'aireg-chat-questions';
  try {
    if (value !== undefined) sessionStorage.setItem(key, String(value));
    const saved = Number(sessionStorage.getItem(key));
    return Number.isInteger(saved) && saved >= 0 ? Math.min(saved, maxResearchQuestions) : 0;
  } catch {
    return value ?? 0;
  }
}

function conversationLimitReached() {
  return researchQuestions >= maxResearchQuestions;
}

function savedRetrieval(value) {
  const key = 'aireg-agent-retrieval';
  try {
    if (value === null) sessionStorage.removeItem(key);
    else if (value !== undefined) sessionStorage.setItem(key, value);
    const saved = sessionStorage.getItem(key);
    return saved === 'hybrid' || saved === 'lexical' ? saved : undefined;
  } catch {
    return undefined;
  }
}

function lockRetrieval(mode) {
  lockedRetrieval = mode;
  savedRetrieval(mode);
}

function syncRetrieval() {
  const fieldset = byId('retrieval-method');
  if (lockedRetrieval) form.elements.retrieval_mode.value = lockedRetrieval;
  fieldset.disabled = !signedIn || Boolean(lockedRetrieval) || Boolean(lastRun());
  byId('reset-search').hidden = !lockedRetrieval || !byId('research').hidden || Boolean(lastRun());
  const note = byId('retrieval-note');
  const text = lockedRetrieval ? 'Search type is locked for this chat. Start a new chat to change it.'
    : signedIn ? 'You can change the search type until you send your first message.' : '';
  if (note.textContent !== text) note.textContent = text;
}

function resetConversation() {
  clearActive();
  lastRun(null);
  researchQuestions = chatQuestionCount(0);
  lastScenario = undefined;
  followUpDraft = undefined;
  pendingQuestion = undefined;
  selectedScope = undefined;
  form.reset();
  lockedRetrieval = undefined;
  savedRetrieval(null);
  byId('research-context').open = false;
  byId('recorded-examples').open = false;
  byId('product-link').open = false;
  markSuggestion();
  for (const id of ['conversation-turns', 'conversation-history', 'result']) byId(id).replaceChildren();
  setStatus('');
  byId('research').hidden = true;
  byId('main').classList.remove('chat-open');
  syncComposer();
}

function newChat() {
  resetConversation();
  byId('question').focus();
}

function clearActive() {
  active = null;
  clearTimeout(timer);
}

function lastRun(id) {
  try {
    if (id === null) sessionStorage.removeItem('aireg-agent-run');
    if (typeof id === 'string') sessionStorage.setItem('aireg-agent-run', id);
    return sessionStorage.getItem('aireg-agent-run');
  } catch {
    return null;
  }
}

const supportedMarkets = new Set(['EU', 'US', 'GB', 'SG', 'INTL', 'CN', 'JP', 'AE', 'AU', 'SA', 'IN']);
const marketAliases = {
  UK: 'GB', 'UNITED KINGDOM': 'GB', 'EUROPEAN UNION': 'EU', 'UNITED STATES': 'US', USA: 'US',
  SINGAPORE: 'SG', CHINA: 'CN', JAPAN: 'JP', UAE: 'AE', AUSTRALIA: 'AU', 'SAUDI ARABIA': 'SA', INDIA: 'IN',
};

function marketCodes(value) {
  const codes = value.toUpperCase().split(',').map(part => part.trim())
    .map(code => Object.hasOwn(marketAliases, code) ? marketAliases[code] : code);
  return codes.length <= 3 && new Set(codes).size === codes.length &&
    codes.every(code => supportedMarkets.has(code)) ? codes : undefined;
}

function today() {
  return new Date().toISOString().slice(0, 10);
}

function validDate(date) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return false;
  const parsed = new Date(date);
  return !Number.isNaN(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === date;
}

const dateReference = /\b(?:as of|as at|before|after)\s+(?:the end of\s+)?(?:\d|january|february|march|april|may|june|july|august|september|october|november|december)/i;
const isoDate = /\b\d{4}-\d{2}-\d{2}\b/g;

function hasDate(question) {
  return Boolean(question.match(isoDate) || dateReference.test(question));
}

function scenarioFromForm() {
  const scenario = { question: byId('question').value.trim().replace(/\s+/g, ' '),
    retrieval_mode: lockedRetrieval ?? form.elements.retrieval_mode.value };
  if (expandedCorpus) {
    scenario.corpus = 'expanded';
    const pasted = [...scenario.question.matchAll(/https?:\/\/[^\s<>]+/gi)];
    const formAddress = byId('product-url').value.trim();
    if (pasted.length > 1 || (pasted.length === 1 && formAddress)) {
      throw new Error('Add one product link per question.');
    }
    const address = formAddress || pasted[0]?.[0];
    if (address) {
      let url;
      try { url = new URL(address); } catch { throw new Error('Enter a public HTTPS product link.'); }
      if (url.protocol !== 'https:' || url.username || url.password || url.port || url.search || !url.hostname.includes('.')) {
        throw new Error('Enter a public HTTPS product link without a sign-in or query string.');
      }
      url.hash = '';
      scenario.product_url = url.href;
      if (pasted.length) scenario.question = scenario.question.replace(pasted[0][0], '').trim();
      scenario.question ||= 'What AI regulations or guidance should I check for this product?';
    }
    const markets = byId('markets').value.trim();
    if (markets) {
      const codes = marketCodes(markets);
      if (!codes) {
        throw new Error('Use up to three supported jurisdiction codes, separated by commas.');
      }
      scenario.jurisdictions = codes;
    }
  } else {
    scenario.jurisdiction = 'EU';
  }
  const facts = {};
  const bytes = text => new TextEncoder().encode(text).length;
  if (bytes(scenario.question) > 600) throw new Error('Shorten the research question.');
  if (byId('role').value) scenario.organisation_role = byId('role').value;
  const dates = [...new Set(scenario.question.match(isoDate) ?? [])];
  const date = byId('as-of').value || (dates.length === 1 ? dates[0] : hasDate(scenario.question) ? '' : today());
  if (validDate(date)) scenario.as_of = date;
  for (const [field, key] of [['purpose', 'system_purpose'], ['people', 'affected_people'], ['location', 'operation_location']]) {
    const value = byId(field).value.trim();
    if (bytes(value) > 400) throw new Error('Shorten the scenario fact about ' + field + '.');
    if (value) facts[key] = value;
  }
  if (Object.keys(facts).length) scenario.facts = facts;
  return scenario;
}

function showLive() {
  byId('main').classList.add('chat-open');
  byId('research').hidden = false;
  byId('research-title').textContent = 'Conversation';
  byId('mode').textContent = publicAccess ? 'Live research' : 'Tester research';
  output.replaceChildren();
}

function addTurn(text, sender = 'user') {
  const turn = el('div', undefined, 'chat-turn ' + sender);
  turn.append(el('span', sender === 'user' ? 'You: ' : 'Research Agent: ', 'sr-only'), el('p', text));
  byId('conversation-turns').append(turn);
}

function archiveConversation() {
  const turns = byId('conversation-turns');
  if (!turns.childElementCount && !active?.result?.brief) return;
  const previous = el('div', undefined, 'conversation-previous');
  previous.append(...turns.children);
  renderBrief(active?.result?.brief, previous, active?.result?.scenarioContext?.requestedAsOf);
  byId('conversation-history').append(previous);
}

function researchBusy() {
  return checkingScope || Boolean(active && (active.submitting || active.cancelling ||
    (inProgress.has(active.status) && !active.retry)));
}

function syncComposer() {
  syncRetrieval();
  const answering = pendingQuestion || active?.status === 'awaiting_clarification';
  const capped = !answering && conversationLimitReached();
  const busy = researchBusy();
  const field = byId('question');
  field.placeholder = answering ? 'Type your reply…' : capped ? 'Start a new chat to keep going' : lastScenario ? 'Ask a follow-up question…'
    : scenarioPlaceholder;
  field.labels[0].textContent = answering ? 'Your reply' : 'Your regulatory question';
  byId('preview').textContent = answering ? 'Reply' : 'Send';
  // Retry an interrupted start with its original key, or explicitly start over.
  field.readOnly = busy || capped || Boolean(active?.retry && inProgress.has(active.status));
  byId('preview').disabled = field.readOnly;
  const note = byId('thread-note');
  const nudge = !busy && !answering && researchQuestions === maxResearchQuestions - 1;
  note.hidden = !(capped && !busy) && !nudge;
  const guidance = capped && !busy ? 'This chat has reached its follow-up limit. Choose New chat to keep going.'
    : nudge ? 'You have one follow-up left in this chat. Choose New chat if you want to ask about something else.' : '';
  if (note.textContent !== guidance) note.textContent = guidance;
  for (const button of document.querySelectorAll('[data-question], [data-starter]')) {
    button.disabled = busy || capped || Boolean(answering);
  }
}

function scopeView(preview, scenario, topic) {
  if (selectedScope !== scenario) return;
  if (preview.status === 'ready') {
    pendingQuestion = undefined;
    const confirmed = preview.scope?.historicalEvidenceOnly
      ? { ...scenario, jurisdictions: preview.scope.jurisdictions }
      : { ...scenario, research_goals: preview.goals.map(goal => goal.id) };
    const body = { scenario: confirmed, brief_mode: 'collaborative', use_model: true,
      max_tool_calls: publicAccess ? 3 : 6 };
    const run = { status: 'prepared', events: new Map(), cursor: 0,
      key: crypto.randomUUID(), body, scenario: confirmed, topic };
    active = run;
    renderRun(run);
    void startRun(run);
    return;
  }
  const warning = preview.warnings?.[0];
  setStatus('');
  if (preview.status === 'clarification_required') {
    const code = warning?.code;
    pendingQuestion = { code, scenario, topic };
    const suffix = code === 'date_required' ? ' Reply with a date like 2026-07-27.'
      : code === 'jurisdiction_limit' || code === 'jurisdiction_required' ? ' For example, UK, EU, US.' : '';
    addTurn((warning?.message ?? 'Could you narrow the question?') + suffix, 'agent');
    output.append(action('Ask a different question', () => {
      pendingQuestion = undefined;
      output.replaceChildren();
      syncComposer();
      byId('question').focus();
    }), action('New chat', newChat));
  } else {
    pendingQuestion = undefined;
    addTurn(warning?.message ?? 'I couldn’t find a supported research scope for that question.', 'agent');
    output.append(action('New chat', newChat));
  }
  syncComposer();
  byId('question').focus();
}

function readEvents(run, events) {
  for (const event of events ?? []) {
    if (event.eventId) run.events.set(event.eventId, event.type);
  }
}

function renderRun(run) {
  if (active !== run) return;
  const previous = document.activeElement?.dataset.action;
  showLive();
  if (!run.error && !run.note && (inProgress.has(run.status) || run.cancelling)) {
    setStatus(progressText(run), true);
  } else {
    setStatus(run.error || (run.result?.evidenceSource === 'fixtures' &&
      (run.status === 'completed' || run.status === 'partial')
      ? 'Fixture run finished using test evidence.'
      : outcomes[run.status] ?? 'Research status unavailable.'));
  }
  if (run.note) output.append(el('p', run.note));
  const timeline = el('ol', undefined, 'timeline');
  for (const type of run.events.values()) {
    if (stages[type]) timeline.append(el('li', stages[type]));
  }
  const history = el('details', undefined, 'run-history');
  history.append(el('summary', 'Research steps'), timeline);
  let followUp;
  if (run.result?.brief && !inProgress.has(run.status)) {
    const requested = run.result.scenarioContext?.retrievalMode;
    const fallbackMarkets = run.result.research?.questions?.filter(question =>
      requested === 'hybrid' && question.actualRetrievalMode === 'lexical');
    const events = run.result.events ?? [...run.events.values()];
    const noticeType = ['model_monthly_limit', 'model_budget_limit', 'model_request_limit']
      .find(type => events.includes(type));
    if (noticeType) {
      const notice = el('p', modelNotices[noticeType], 'research-box model-limit-note');
      notice.setAttribute('role', 'status');
      output.append(notice);
    }
    followUp = renderBrief(run.result.brief, output, run.result.scenarioContext?.requestedAsOf);
    if (requested === 'lexical' && run.result.brief.navigation?.gaps?.some(
      gap => gap.reason === 'insufficient_coverage')) {
      output.append(el('p', 'If the source uses different words or another language, start a new chat and try Hybrid search.', 'small'));
    }
    if (fallbackMarkets?.length) {
      output.querySelector('.brief-reasoning')?.append(el('p', 'We searched by keyword for ' +
        [...new Set(fallbackMarkets.map(question => question.jurisdiction))].join(', ') + '.', 'small'));
    }
  }
  const actions = el('div', undefined, 'actions');
  if (run.result?.clarification?.field === 'product_context' && run.status === 'awaiting_clarification') {
    const context = run.result.clarification.productContext;
    const panel = productPanel(context, true);
    const choices = el('div', undefined, 'actions');
    if (context.status === 'review') {
      const confirm = action('Confirm these details', () => answerProduct(run, 'confirm'));
      confirm.dataset.action = 'confirm-product';
      choices.append(confirm);
    }
    const skip = action('Continue without product details', () => answerProduct(run, 'skip'));
    skip.dataset.action = 'skip-product';
    choices.append(skip);
    panel.append(choices);
    output.append(panel);
    if (!run.productReviewShown) {
      run.productReviewShown = true;
      const heading = panel.querySelector('h3');
      heading.tabIndex = -1;
      heading.focus();
    }
  } else if (run.result?.clarification && run.status === 'awaiting_clarification') {
    const prompt = run.result.clarification.prompt;
    if (!run.clarifications?.has(prompt)) {
      run.clarifications ??= new Set();
      run.clarifications.add(prompt);
      addTurn(prompt, 'agent');
      byId('question').focus();
    }
    const choices = el('div', undefined, 'actions');
    for (const role of run.result.clarification.choices) {
      const button = action(roleNames[role] ?? role, () => {
        answerRole(run, role, roleNames[role] ?? role);
      });
      button.dataset.action = role;
      button.disabled = Boolean(run.submitting);
      choices.append(button);
    }
    output.append(choices);
  }
  if (run.id && (inProgress.has(run.status) || run.status === 'awaiting_clarification')) {
    const cancel = action('Cancel research', () => void cancelRun(run));
    cancel.dataset.action = 'cancel';
    cancel.disabled = Boolean(run.cancelling || !Number.isInteger(run.revision));
    actions.append(cancel);
  }
  if (run.retry) actions.append(retryButton(run.retry, run.retryAt));
  if (run.status === 'completed' || run.status === 'partial') {
    if (followUp && !conversationLimitReached()) actions.append(action(followUp, () => {
      followUpDraft = followUp;
      byId('question').value = followUp;
      byId('question').focus();
    }));
    const brief = run.result?.brief;
    if (brief && (run.status === 'completed' || brief.navigation?.productContext?.status === 'confirmed' ||
        output.querySelector('.brief-evidence .source a'))) {
      const download = action('Download Full Report', async () => {
        download.disabled = true;
        const feedback = byId('download-status');
        try {
          const { downloadBrief } = await import('./brief-pdf.js');
          await downloadBrief(output, run.status, () => active === run && download.isConnected);
        } catch {
          if (download.isConnected) feedback.textContent = 'The PDF could not be created. Try again.';
        } finally {
          download.disabled = false;
        }
      });
      actions.append(download);
    }
    const variation = action('Try a variation', () => {
      const scope = run.result?.scenarioContext;
      const facts = run.result?.brief?.scenarioFacts ?? run.scenario?.facts;
      byId('question').value = scope?.question ?? run.scenario?.question ?? '';
      byId('as-of').value = scope?.requestedAsOf ?? run.scenario?.as_of ?? '';
      byId('role').value = run.result?.brief?.applicability?.organisationRole ?? run.scenario?.organisation_role ?? '';
      byId('purpose').value = facts?.system_purpose ?? '';
      byId('people').value = facts?.affected_people ?? '';
      byId('location').value = facts?.operation_location ?? '';
      byId('markets').value = scope?.jurisdictions?.join(', ') ?? '';
      byId('question').focus();
    });
    if (!conversationLimitReached()) (followUp ? output.querySelector('.brief-reasoning') ?? actions : actions).append(variation);
  }
  if (['completed', 'partial', 'cancelled', 'unavailable'].includes(run.status) ||
      (run.error && !run.submitting)) actions.append(action('New chat', newChat));
  if (actions.children.length) output.append(actions);
  const feedback = el('p', '', 'small');
  feedback.id = 'download-status';
  feedback.setAttribute('role', 'status');
  output.append(feedback);
  if (timeline.children.length) (output.querySelector('.brief-reasoning') ?? output).append(history);
  syncComposer();
  if (previous) {
    [...output.querySelectorAll('[data-action]')].find(item => item.dataset.action === previous && !item.disabled)?.focus();
  }
}

function acceptResult(run, result) {
  if (active !== run) return;
  if (result.revision < (run.revision ?? 0)) return;
  run.result = result;
  const retrieval = result.scenarioContext?.retrievalMode;
  if (!lockedRetrieval && (retrieval === 'hybrid' || retrieval === 'lexical')) {
    lockRetrieval(retrieval);
  }
  run.status = result.status;
  run.error = '';
  if (!inProgress.has(result.status)) {
    run.note = '';
    run.retry = null;
  }
  run.revision = result.revision;
  if (!byId('conversation-turns').childElementCount && result.scenarioContext?.question) {
    addTurn(result.scenarioContext.question);
  }
  if (result.status === 'completed' || result.status === 'partial') {
    lastScenario = {
      question: run.topic ?? result.scenarioContext?.question ?? run.scenario?.question,
      jurisdictions: result.scenarioContext?.jurisdictions ?? run.scenario?.jurisdictions,
      asOf: result.scenarioContext?.requestedAsOf ?? run.scenario?.as_of,
    };
  }
  readEvents(run, result.eventStream);
  if (!inProgress.has(run.status)) clearTimeout(timer);
  const showSummary = !run.reconnected && !run.presentedBrief && result.brief &&
    ['completed', 'partial'].includes(run.status) &&
    (form.contains(document.activeElement) || output.contains(document.activeElement));
  renderRun(run);
  if (showSummary) {
    run.presentedBrief = true;
    const heading = output.querySelector('.brief-tldr h3');
    if (heading) {
      heading.tabIndex = -1;
      heading.focus();
    }
  }
}

function schedule(run, delay = 2500) {
  clearTimeout(timer);
  if (active === run) timer = setTimeout(() => void pollRun(run), delay);
}

async function pollRun(run) {
  if (active !== run || !run.id || run.retry) return;
  try {
    const progress = await request('/api/runs/' + run.id + '/progress?after=' + run.cursor);
    if (active !== run || run.retry) return;
    if (run.result && !inProgress.has(run.result.status) && !run.submitting &&
        progress.revision <= run.result.revision && inProgress.has(progress.status)) return;
    run.cursor = progress.cursor;
    run.revision = progress.revision;
    run.status = progress.status;
    run.error = '';
    readEvents(run, progress.events);
    if (inProgress.has(run.status)) {
      renderRun(run);
      schedule(run);
    } else {
      acceptResult(run, await request('/api/runs/' + run.id));
    }
  } catch (error) {
    if (active !== run) return;
    if (run.retry) return;
    if (error.code === 409 && run.submitting && !error.runUnavailable) {
      schedule(run);
      return;
    }
    showRunError(run, error, () => schedule(run, 0));
  }
}

function showRunError(run, error, retry) {
  if (active !== run) return;
  const unavailable = error.runUnavailable || [401, 403, 404].includes(error.code);
  run.error = error.runUnavailable || error.code === 404
    ? 'This research run is no longer available. Start a new chat to continue.' : message(error);
  run.retryAt = Date.now() + Math.max(0, error.retry || 0) * 1000;
  run.retry = unavailable ? null : () => {
    run.error = '';
    run.retry = null;
    renderRun(run);
    retry();
  };
  clearTimeout(timer);
  if (unavailable) {
    lastRun(null);
    run.status = 'unavailable';
    run.result = undefined;
  }
  renderRun(run);
}

async function startRun(run) {
  if (active !== run) return;
  run.submitting = true;
  run.retry = null;
  run.note = '';
  try {
    const options = { method: 'POST', body: run.body, key: run.key };
    const reservation = await request('/api/runs/prepare', options);
    if (active !== run) return;
    if (!/^[a-f0-9]{32}$/.test(reservation.runId)) throw new Error('The Agent did not reserve a valid run.');
    if (!run.id) researchQuestions = chatQuestionCount(Math.min(maxResearchQuestions, researchQuestions + 1));
    run.id = reservation.runId;
    lastRun(run.id);
    syncComposer();
    schedule(run, 0);
    const result = await request('/api/runs', options);
    run.submitting = false;
    acceptResult(run, result);
  } catch (error) {
    run.submitting = false;
    showRunError(run, error, () => void startRun(run));
  }
}

function submitMutation(run, change, body) {
  const key = crypto.randomUUID();
  async function send() {
    if (active !== run) return;
    run.submitting = true;
    run.status = 'running';
    run.retry = null;
    run.note = '';
    renderRun(run);
    schedule(run);
    try {
      const result = await request('/api/runs/' + run.id + '/' + change, { method: 'POST', body, key });
      run.submitting = false;
      acceptResult(run, result);
    } catch (error) {
      run.submitting = false;
      showRunError(run, error, () => void send());
    }
  }
  void send();
}

async function cancelRun(run) {
  if (active !== run) return;
  run.cancelling = true;
  const options = { method: 'POST', body: { revision: run.revision }, key: crypto.randomUUID() };
  renderRun(run);
  try {
    const paused = run.status === 'awaiting_clarification';
    const response = await request('/api/runs/' + run.id + (paused ? '/cancel' : '/cancel-request'), options);
    if (active !== run) return;
    if (paused) {
      acceptResult(run, response);
      return;
    }
    run.note = response.status === 'cancellation_requested'
      ? 'Cancellation requested. Waiting for the next safe stopping point.' : 'The run has already finished.';
    schedule(run, 0);
  } catch (error) {
    run.cancelling = false;
    if (error.runUnavailable || [401, 403, 404].includes(error.code)) showRunError(run, error);
    else if (active === run) run.note = message(error);
  } finally {
    run.cancelling = false;
    renderRun(run);
  }
}

function reconnect() {
  const id = lastRun();
  if (!signedIn || !/^[a-f0-9]{32}$/.test(id ?? '')) return;
  if (active || checkingScope || byId('research').hidden === false) return;
  active = { id, status: 'reconnecting', reconnected: true, events: new Map(), cursor: 0 };
  renderRun(active);
  schedule(active, 0);
}

async function reviewScenario(scenario, previous, topic) {
  selectedScope = scenario;
  showLive();
  checkingScope = true;
  syncComposer();
  setStatus('Checking your scenario…', true);
  try {
    const preview = await request('/api/runs/preview', { method: 'POST', body: { scenario } });
    if (selectedScope !== scenario) return;
    if (previous?.question && (preview.status !== 'unsupported' ||
      preview.warnings?.[0]?.code === 'unsupported_question')) {
      const followUp = scenario.question;
      const contextual = { ...scenario, question: followUp + ' Previous scenario: ' + previous.question };
      if (new TextEncoder().encode(contextual.question).length <= 600) {
        const markets = preview.scope?.jurisdictions?.length ? preview.scope.jurisdictions : previous.jurisdictions;
        if (scenario.corpus === 'expanded' && markets?.length) contextual.jurisdictions = markets;
        if (!byId('as-of').value && !hasDate(followUp) && validDate(previous.asOf)) contextual.as_of = previous.asOf;
        await reviewScenario(contextual, undefined, previous.question);
        return;
      }
      if (preview.status !== 'ready') {
        setStatus('Could you restate the question with the market and key details?');
        return;
      }
    }
    scopeView(preview, scenario, topic);
  } catch (error) {
    if (selectedScope === scenario) {
      setStatus(message(error));
      if (!error.code || error.code === 429 || error.code >= 500) {
        output.append(retryButton(() => void reviewScenario(scenario, previous, topic),
          Date.now() + (error.retry || 0) * 1000));
      }
      output.append(action('New chat', newChat));
    }
  } finally {
    checkingScope = false;
    syncComposer();
  }
}

function answerProduct(run, decision, description) {
  if (run.submitting) return;
  byId('question').value = '';
  submitMutation(run, 'clarify', { revision: run.result.revision, product_decision: decision,
    ...(description ? { product_description: description } : {}) });
}

function answerRole(run, role, label) {
  if (run.submitting || !run.result?.clarification?.choices.includes(role)) return;
  addTurn(label);
  byId('question').value = '';
  submitMutation(run, 'clarify', { revision: run.result.revision, role });
}

async function answerScope(reply) {
  const { code, scenario, topic } = pendingQuestion;
  const next = { ...scenario };
  if (code === 'date_required') {
    const date = reply.toLowerCase() === 'today' ? today() : reply;
    if (!validDate(date)) {
      setStatus('Use a date like 2026-07-27, or reply “today”.');
      return;
    }
    next.as_of = date;
  } else if (code === 'jurisdiction_required' || code === 'jurisdiction_limit') {
    const codes = marketCodes(reply);
    if (codes) next.jurisdictions = codes;
    else if (code === 'jurisdiction_required' && !reply.includes(',') &&
        new TextEncoder().encode(reply).length <= 400) {
      next.facts = { ...scenario.facts, operation_location: reply };
    } else {
      setStatus('Choose up to three markets, for example UK, EU, US.');
      return;
    }
  } else {
    next.question = reply;
  }
  addTurn(reply);
  byId('question').value = '';
  await reviewScenario(next, undefined, topic);
}

async function sendMessage() {
  if (researchBusy() || (active?.retry && inProgress.has(active.status))) return;
  if (!sessionLoaded || (publicAccess && !signedIn)) {
    try {
      await connectSession();
    } catch (error) {
      showSessionError(error);
      byId('session-note').focus();
      return;
    }
  }
  if (!signedIn) {
    if (liveEnabled && !publicAccess) {
      byId('tester-access').open = true;
      byId('demo-pass').focus();
    } else {
      byId('session-note').focus();
    }
    return;
  }
  if (researchBusy()) return;
  const reply = byId('question').value.trim().replace(/\s+/g, ' ');
  if (!reply && (!expandedCorpus || !byId('product-url').value.trim()
      || pendingQuestion || active?.status === 'awaiting_clarification')) return;
  if (pendingQuestion) {
    await answerScope(reply);
    return;
  }
  if (active?.status === 'awaiting_clarification') {
    if (active.result?.clarification?.field === 'product_context') {
      if (reply.length > 240) {
        setStatus('Describe what the product does in 240 characters or fewer.');
        return;
      }
      answerProduct(active, 'describe', reply);
      return;
    }
    const answer = reply.toLowerCase().replace(/[.!?]/g, '').replaceAll('’', "'");
    const role = /^(?:provider|(?:we )?build(?: it| or supply it)?|(?:we )?supply it)$/.test(answer) ? 'provider'
      : /^(?:deployer|(?:we )?use it)$/.test(answer) ? 'deployer'
        : /^(?:unknown|(?:i'm )?not sure|i don't know)$/.test(answer) ? 'unknown' : undefined;
    if (!role || !active.result?.clarification?.choices.includes(role)) {
      setStatus('Reply “we build it”, “we use it”, or “not sure”, or select a reply above.');
      return;
    }
    answerRole(active, role, reply);
    return;
  }
  if (conversationLimitReached()) return;
  try {
    const scenario = scenarioFromForm();
    if (!lockedRetrieval) lockRetrieval(scenario.retrieval_mode);
    const refersBack = /\b(?:that|those|these|it|they|them|this (?:rule|law|requirement|obligation))\b|^what about\b/i
      .test(scenario.question);
    const previous = refersBack || scenario.question === followUpDraft ? lastScenario : undefined;
    followUpDraft = undefined;
    archiveConversation();
    clearActive();
    lastRun(null);
    addTurn(scenario.question);
    byId('question').value = '';
    byId('product-url').value = '';
    byId('product-link').open = false;
    const review = reviewScenario(scenario, previous);
    byId('conversation-turns').lastElementChild?.scrollIntoView({ block: 'nearest' });
    await review;
  } catch (error) {
    showLive();
    setStatus(message(error));
  }
}

byId('reset-search').addEventListener('click', newChat);
byId('product-url').addEventListener('invalid', () => {
  byId('product-link').open = true;
});
form.addEventListener('submit', event => {
  event.preventDefault();
  if (byId('question').value.trim() || byId('product-url').value.trim()) void sendMessage();
  else byId('question').focus();
});
byId('question').addEventListener('keydown', event => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || byId('preview').disabled) return;
  event.preventDefault();
  form.requestSubmit();
});
form.addEventListener('input', () => {
  markSuggestion();
});
for (const button of document.querySelectorAll('[data-starter]')) {
  button.addEventListener('click', () => setReplay(button.dataset.starter));
}
for (const button of document.querySelectorAll('[data-question]')) {
  button.addEventListener('click', () => {
    byId('question').value = examples[button.dataset.question];
    byId('question').focus();
  });
}
byId('sign-in').addEventListener('submit', async event => {
  event.preventDefault();
  if (publicAccess) return;
  const field = byId('demo-pass');
  const pass = field.value;
  field.value = '';
  try {
    sessionState(await request('/api/demo-session', { method: 'POST', body: { pass } }));
    byId('access-status').textContent = 'Tester session active.';
    byId('question').focus();
    reconnect();
  } catch (error) {
    byId('access-status').textContent = error.code === 401 ? 'Demo pass not recognised.' : message(error);
    field.focus();
  }
});
byId('sign-out').addEventListener('click', async () => {
  if (publicAccess) return;
  try {
    sessionState(await request('/api/demo-session', { method: 'DELETE' }));
    resetConversation();
    byId('access-status').textContent = 'Signed out.';
    byId('demo-pass').focus();
  } catch (error) {
    byId('access-status').textContent = message(error);
  }
});

void connectSession().then(reconnect, showSessionError);
try {
  replays = await request('/assets/replays.json');
  byId('recorded-examples').hidden = !replays.length;
} catch {
  // Live research remains available if the recorded examples fail to load.
}
