const translations = JSON.parse(document.querySelector('#locale-data').textContent);
function t(text) {
  if (Object.prototype.hasOwnProperty.call(translations, text)) return translations[text];
  for (const [source, translated] of Object.entries(translations)) {
    if (!source.includes('${')) continue;
    const names = [...source.matchAll(/\$\{([^}]+)\}/g)].map(m => m[1]);
    let pattern = '', last = 0;
    for (const match of source.matchAll(/\$\{[^}]+\}/g)) {
      pattern += source.slice(last, match.index).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '(.*?)';
      last = match.index + match[0].length;
    }
    pattern += source.slice(last).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const match = text.match(new RegExp('^' + pattern + '$', 's'));
    if (match) {
      let value = translated;
      names.forEach((name, i) => { value = value.split('${' + name + '}').join(match[i + 1]); });
      return value;
    }
  }
  return text;
}
document.querySelector('#language-select').addEventListener('change', event => {
  location.href = '/?lang=' + encodeURIComponent(event.target.value);
});
