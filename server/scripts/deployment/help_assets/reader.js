const {version, topic} = document.documentElement.dataset;
const base = 'https://context-b.github.io/RokoRAG/wslc/' + version + '/';
const items = Array.from(document.querySelectorAll('nav li'));
document.querySelector('#search').addEventListener('input', event => {
  const query = event.target.value.trim().toLowerCase();
  for (const item of items) item.hidden = !item.textContent.toLowerCase().includes(query);
});

// A hosted correction supplies article content only. Rebuild trusted document
// elements so downloaded HTML cannot execute with Console or local-file privileges.
function copyArticle(node) {
  if (node.nodeType === Node.TEXT_NODE) return document.createTextNode(node.textContent);
  const tags = 'article p a ul ol li h1 h2 h3 h4 h5 h6 pre code em strong blockquote table thead tbody th tr td hr br img'.split(' ');
  if (!tags.includes(node.localName)) throw Error('Unsupported article markup');
  const el = document.createElement(node.localName);
  if (node.id) el.id = node.id;
  if (el.localName === 'a') {
    const href = node.getAttribute('href') || '';
    if (!items.some(item => item.firstElementChild.getAttribute('href') === href.split('#')[0]) &&
        !href.startsWith('https://')) throw Error('Unknown article link');
    el.href = href;
  }
  if (el.localName === 'img') {
    const src = node.getAttribute('src');
    if (!/^data:image\/(jpeg|png|webp);base64,[A-Za-z0-9+/]+=*$/.test(src)) throw Error('Unknown illustration');
    el.src = src;
    el.alt = node.getAttribute('alt') || '';
  }
  for (const child of node.childNodes) el.append(copyArticle(child));
  return el;
}

async function openTopic() {
  const source = document.querySelector('#source');
  if (location.href.startsWith(base)) {
    source.textContent = 'RokoRAG ' + version + ' · Hosted guide';
    return;
  }
  // Keep local content readable from the first paint, including on a stalled network.
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 2000);
  try {
    const response = await fetch(base + topic + '.json', {credentials: 'omit', referrerPolicy: 'no-referrer',
      signal: controller.signal, redirect: 'error', cache: 'no-cache'});
    if (!response.ok) return;
    const data = await response.json();
    if (data.version !== version || data.topic !== topic || data.platform !== 'wslc' ||
        typeof data.article !== 'string' || typeof data.title !== 'string') return;
    const template = document.createElement('template');
    template.innerHTML = data.article;
    const article = copyArticle(template.content.firstElementChild);
    const anchor = decodeURIComponent(location.hash.slice(1));
    const section = anchor && article.querySelector('#' + CSS.escape(anchor));
    if (anchor && !section) return;
    if (controller.signal.aborted) return;
    document.getElementById('content').replaceChildren(article);
    document.querySelector('h1').textContent = data.title;
    source.textContent = 'RokoRAG ' + version + ' · Hosted guide';
    if (section) section.scrollIntoView();
  } catch {
    // DNS failures, private networks, and invalid published topics retain the packaged article.
  } finally {
    clearTimeout(timeout);
  }
}
openTopic();
