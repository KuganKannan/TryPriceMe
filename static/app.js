const queryInput = document.getElementById('query');
const searchBtn  = document.getElementById('search-btn');
const voiceBtn   = document.getElementById('voice-btn');
const output     = document.getElementById('output');
const sourcesEl  = document.getElementById('sources');

let currentRegion = 'us';
let isRecording = false;
let recognition = null;

const REGION_STORES = {
  us:     ['Amazon', 'eBay', 'Walmart', 'Best Buy', 'Target', 'Newegg'],
  uk:     ['Amazon UK', 'eBay UK', 'Argos', 'Currys'],
  in:     ['Amazon IN', 'Flipkart'],
  au:     ['Amazon AU', 'JB Hi-Fi'],
  global: ['Amazon', 'eBay', 'AliExpress', 'Newegg'],
};

const CURRENCY_SYMBOLS = {
  USD: '$', GBP: '£', EUR: '€', INR: '₹', AUD: 'A$',
};

// Maps source names to CSS class names (Amazon variants all share tag-Amazon styling)
const SOURCE_CLASSES = {
  'Amazon':     'tag-Amazon',
  'Amazon UK':  'tag-Amazon',
  'Amazon IN':  'tag-Amazon',
  'Amazon AU':  'tag-Amazon',
  'eBay':       'tag-eBay',
  'eBay UK':    'tag-eBay',
  'Walmart':    'tag-Walmart',
  'Best Buy':   'tag-Best-Buy',
  'Target':     'tag-Target',
  'Newegg':     'tag-Newegg',
  'Argos':      'tag-Argos',
  'Currys':     'tag-Currys',
  'Flipkart':   'tag-Flipkart',
  'JB Hi-Fi':   'tag-JBHiFi',
  'AliExpress': 'tag-AliExpress',
};

function sourceClass(source) {
  return SOURCE_CLASSES[source] || 'tag-other';
}

function updateSourceBadges(region) {
  const stores = REGION_STORES[region] || REGION_STORES.us;
  sourcesEl.innerHTML = stores.map(s => `<span class="src-badge">${esc(s)}</span>`).join('');
}

// Region tab handling
document.querySelectorAll('.region-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.region-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    currentRegion = btn.dataset.region;
    updateSourceBadges(currentRegion);
    output.innerHTML = `<div class="state"><div class="icon">&#128269;</div>Select a region and enter a product to compare prices.</div>`;
  });
});

queryInput.addEventListener('keydown', e => { if (e.key === 'Enter') doSearch(); });

async function doSearch() {
  const q = queryInput.value.trim();
  if (!q) return;

  const storeCount = (REGION_STORES[currentRegion] || REGION_STORES.us).length;

  searchBtn.disabled = true;
  output.innerHTML = `
    <div class="state">
      <div class="spinner-ring"></div><br/>
      Searching ${storeCount} store${storeCount !== 1 ? 's' : ''}…
    </div>`;

  try {
    const res  = await fetch(`/api/search?q=${encodeURIComponent(q)}&region=${currentRegion}`);
    const data = await res.json();

    if (data.error) {
      output.innerHTML = `<div class="error-box">&#9888; ${esc(data.error)}</div>`;
      return;
    }

    if (!data.results || data.results.length === 0) {
      output.innerHTML = `
        <div class="state">
          <div class="icon">&#128533;</div>
          No results found for "<strong>${esc(q)}</strong>". Try a different search.
        </div>`;
      return;
    }

    renderResults(data, q);
  } catch (err) {
    output.innerHTML = `<div class="error-box">&#9888; Network error: ${esc(err.message)}</div>`;
  } finally {
    searchBtn.disabled = false;
  }
}

function renderStars(rating) {
  if (!rating) return '';
  const full  = Math.floor(rating);
  const half  = (rating - full) >= 0.5 ? 1 : 0;
  const empty = 5 - full - half;
  return '★'.repeat(full) + (half ? '½' : '') + '☆'.repeat(empty);
}

function renderRatingHtml(rating, reviewCount) {
  if (!rating) return '';
  const stars   = renderStars(rating);
  const reviews = reviewCount ? ` <span class="review-count">(${reviewCount.toLocaleString()})</span>` : '';
  return `<span class="rating-row"><span class="stars">${stars}</span><span class="rating-val">${rating.toFixed(1)}</span>${reviews}</span>`;
}

function renderResults(data, q) {
  const { results, best_price, avg_price, highest_price, count, symbol,
          recommended_index, recommended_reason } = data;
  const sym    = symbol || CURRENCY_SYMBOLS[data.currency] || '$';
  const recIdx = (typeof recommended_index === 'number') ? recommended_index : 0;

  const savings = highest_price && best_price
    ? (highest_price - best_price).toFixed(2)
    : null;

  const statsHtml = `
    <div class="stats-grid">
      <div class="stat-card highlight">
        <div class="label">Best price</div>
        <div class="value">${sym}${best_price.toFixed(2)}</div>
      </div>
      <div class="stat-card">
        <div class="label">Average price</div>
        <div class="value">${sym}${avg_price.toFixed(2)}</div>
      </div>
      <div class="stat-card">
        <div class="label">${savings ? 'You save up to' : 'Results found'}</div>
        <div class="value">${savings ? sym + savings : count}</div>
      </div>
    </div>`;

  const rec  = results[recIdx];
  const rSym = CURRENCY_SYMBOLS[rec.currency] || sym;
  const recCard = `
    <div class="rec-card">
      <div class="rec-header">
        <span class="rec-badge">&#9733; Our Pick</span>
        <span class="rec-reason">${esc(recommended_reason || 'Best overall match')}</span>
      </div>
      <div class="rec-body">
        <div class="rec-info">
          <div class="rec-title" title="${esc(rec.title)}">${esc(rec.title)}</div>
          <div class="rec-meta">
            <span class="source-tag ${sourceClass(rec.source)}">${esc(rec.source)}</span>
            ${renderRatingHtml(rec.rating, rec.review_count)}
          </div>
        </div>
        <div class="rec-price-block">
          <div class="rec-price">${rSym}${rec.price.toFixed(2)}</div>
          ${rec.url ? `<a class="price-link" href="${esc(rec.url)}" target="_blank" rel="noopener">View listing &#8594;</a>` : ''}
        </div>
      </div>
    </div>`;

  const cardsHtml = results.map((r, i) => {
    const isBest = i === 0;
    const isRec  = i === recIdx;
    const cSym   = CURRENCY_SYMBOLS[r.currency] || sym;
    return `
      <div class="result-card ${isBest ? 'best' : ''}">
        <div class="rank ${isBest ? 'top' : ''}">${i + 1}</div>
        <div class="card-info">
          <div class="card-title" title="${esc(r.title)}">${esc(r.title)}</div>
          <div class="card-meta">
            <span class="source-tag ${sourceClass(r.source)}">${esc(r.source)}</span>
            ${isBest ? '<span class="best-badge">Best price</span>' : ''}
            ${isRec  ? '<span class="rec-inline-badge">&#9733; Our Pick</span>' : ''}
          </div>
          ${renderRatingHtml(r.rating, r.review_count)}
        </div>
        <div class="card-price">
          <div class="price-main">${cSym}${r.price.toFixed(2)}</div>
          ${r.url ? `<a class="price-link" href="${esc(r.url)}" target="_blank" rel="noopener">View listing &#8594;</a>` : ''}
        </div>
      </div>`;
  }).join('');

  output.innerHTML = `
    ${statsHtml}
    ${recCard}
    <div class="results-header">
      <span>${count} results for "<strong>${esc(q)}</strong>"</span>
      <span>Sorted by lowest price</span>
    </div>
    ${cardsHtml}`;
}

function esc(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// Initialise badges for the default region
updateSourceBadges(currentRegion);

// Auto-run from URL params — used when re-running a search from history
(function initFromUrl() {
  const params = new URLSearchParams(window.location.search);
  const q      = params.get('q');
  const region = params.get('region');
  if (!q) return;
  if (region) {
    const btn = document.querySelector(`[data-region="${region}"]`);
    if (btn) {
      document.querySelectorAll('.region-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentRegion = region;
      updateSourceBadges(region);
    }
  }
  queryInput.value = q;
  doSearch();
})();

function toggleVoiceInput() {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

  if (!SpeechRecognition) {
    alert('Speech recognition is not supported in your browser. Please use Chrome or Edge.');
    return;
  }

  if (isRecording) {
    if (recognition) recognition.stop();
    return;
  }

  recognition = new SpeechRecognition();
  recognition.lang = 'en-US';
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;

  recognition.onstart = () => {
    isRecording = true;
    voiceBtn.classList.add('recording');
  };

  recognition.onresult = (e) => {
    const transcript = e.results[0][0].transcript;
    queryInput.value = transcript;
    doSearch();
  };

  recognition.onerror = (e) => {
    if (e.error === 'no-speech') {
      alert('No speech detected. Please try again.');
    } else if (e.error !== 'aborted') {
      alert('Could not recognize speech: ' + e.error);
    }
  };

  recognition.onend = () => {
    isRecording = false;
    voiceBtn.classList.remove('recording');
    recognition = null;
  };

  recognition.start();
}
