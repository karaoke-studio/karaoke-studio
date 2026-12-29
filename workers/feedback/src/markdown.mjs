import { Lexer } from 'marked';

// Both the public Issue and the local preview start with these tokens. Never
// forward raw HTML, link definitions or unterminated fences to the next section.
export function tokenize(source) {
  // Bound nesting and table expansion before parsing anonymous submissions.
  if (source.length <= 32000 && !/^(?:[ \t]*>){24}|^[ \t]*(?:[-+*][ \t]+){24}|^(?:[^|\n]*\|){65}/m.test(source)) {
    try {
      return Lexer.lex(source, { gfm: true, breaks: true });
    } catch { /* Keep malformed input readable, with no active markup. */ }
  }
  return [{ type: 'code', text: source }];
}

// Only expose a public HTTPS destination, and make its host visible even
// when the author chooses a different label. Never fetch linked resources.
export function linkTarget(token) {
  const href = token.href;
  if (!/^https:\/\//i.test(href) || href.length > 1000 ||
      /[\s<>\\@`|[\]\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]|&(?:#|\w+;)/u.test(href)) return null;
  try {
    const url = new URL(href);
    if (url.protocol !== 'https:' || url.username || url.password || url.port ||
        !/^[a-z0-9.-]+\.[a-z][a-z0-9-]*$/i.test(url.hostname) ||
        /\.(?:localhost|local|internal)$/i.test(url.hostname)) return null;
    for (const key of url.searchParams.keys()) {
      if (/password|passwd|token|secret|api[_-]?key|cookie|authorization/i.test(key)) return null;
    }
    const suffix = token.text === href || token.text === url.hostname ? '' : ' (' + url.hostname + ')';
    return { href: url.href, suffix };
  } catch { return null; }
}

function literal(text) {
  // Escaped punctuation cannot assemble another link, image, HTML tag or
  // auto-linked URL when GitHub parses neighboring tokens as Markdown.
  return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replace(/[\\`*_~[\]!|#]/g, '\\$&')
    .replace(/:(?=\/\/)/g, '&#58;').replace(/\bwww\./gi, 'www&#46;');
}

export function ticks(text, minimum) {
  let count = minimum;
  for (const run of text.matchAll(/`+/g)) count = Math.max(count, run[0].length + 1);
  return '`'.repeat(count);
}

function inline(tokens) {
  return tokens.map(t => {
    switch (t.type) {
      case 'strong': return '**' + inline(t.tokens) + '**';
      case 'em': return '*' + inline(t.tokens) + '*';
      case 'del': return '~~' + inline(t.tokens) + '~~';
      case 'br': return '\n';
      case 'codespan': {
        const mark = ticks(t.text, 1);
        const space = /^`|`$|^ .* $/.test(t.text) ? ' ' : '';
        return mark + space + t.text + space + mark;
      }
      case 'link': {
        const dest = linkTarget(t);
        const label = literal(t.text);
        return dest ? '[' + (label || dest.href) + '](<' + dest.href + '>)' + dest.suffix : label;
      }
      // Images become their alt text. No destination or raw HTML is emitted.
      case 'image': return literal(t.text || '▧');
      default: return literal(t.text || '');
    }
  }).join('');
}

function blocks(tokens) {
  return tokens.map(t => {
    switch (t.type) {
      case 'heading': return '#'.repeat(t.depth) + ' ' + inline(t.tokens);
      case 'paragraph':
      case 'text': return t.tokens ? inline(t.tokens) : literal(t.text);
      case 'hr': return '---';
      case 'blockquote': return blocks(t.tokens).replace(/^/gm, '> ');
      case 'list': return t.items.map((item, i) => {
        const prefix = t.ordered ? (Number(t.start) + i) + '. ' : '- ';
        const check = item.task ? (item.checked ? '[x] ' : '[ ] ') : '';
        const content = blocks(item.tokens).replaceAll('\n', '\n' + ' '.repeat(prefix.length));
        return prefix + check + content;
      }).join(t.loose ? '\n\n' : '\n');
      case 'code': {
        const fence = ticks(t.text, 3);
        const lang = /^[a-z0-9_+-]{1,24}$/i.test(t.lang || '') && !/^(mermaid|geojson|topojson|stl|math)$/i.test(t.lang)
          ? t.lang : '';
        return fence + lang + '\n' + t.text + '\n' + fence;
      }
      case 'table': {
        const row = cells => '| ' + cells.map(cell => inline(cell.tokens)).join(' | ') + ' |';
        const sep = t.align.map(a => ({ left: ':---', right: '---:', center: ':---:' }[a] || '---'));
        return [row(t.header), '| ' + sep.join(' | ') + ' |', ...t.rows.map(row)].join('\n');
      }
      case 'space':
      case 'checkbox': return '';
      default: return literal(t.text || '');
    }
  }).filter(Boolean).join('\n\n');
}

export function issueMarkdown(source) {
  const result = blocks(tokenize(source));
  return (result || literal(source)).replaceAll('@', '＠');
}
