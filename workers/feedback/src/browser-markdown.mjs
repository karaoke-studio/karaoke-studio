import { linkTarget, ticks, tokenize } from './markdown.mjs';
import { redact } from './feedback.mjs';

// Build only known DOM nodes. Raw HTML, comments, mentions, and image alt
// text stay text even when the source is a maintainer's GitHub reply.
export function renderMarkdown(target, source, preview = false) {
  const fragment = document.createDocumentFragment();
  const node = (parent, tag) => {
    const element = document.createElement(tag);
    parent.append(element);
    return element;
  };
  function append(parent, tokens) {
    for (const t of tokens) {
      switch (t.type) {
        case 'space': break;
        case 'br': case 'hr': node(parent, t.type); break;
        case 'paragraph': append(node(parent, 'p'), t.tokens); break;
        case 'heading': append(node(parent, 'h' + t.depth), t.tokens); break;
        case 'blockquote': case 'strong': case 'em': case 'del':
          append(node(parent, t.type), t.tokens);
          break;
        case 'list': {
          const list = node(parent, t.ordered ? 'ol' : 'ul');
          if (t.ordered) list.start = t.start;
          for (const item of t.items) append(node(list, 'li'), item.tokens);
          break;
        }
        case 'checkbox': {
          parent.classList.add('task');
          const box = node(parent, 'input');
          box.type = 'checkbox';
          box.checked = t.checked;
          box.disabled = true;
          break;
        }
        case 'table': {
          const table = node(parent, 'table');
          for (const cells of [t.header, ...t.rows]) {
            const row = node(table, 'tr');
            for (const cell of cells) {
              const col = node(row, cell.header ? 'th' : 'td');
              if (cell.align) col.className = cell.align;
              append(col, cell.tokens);
            }
          }
          break;
        }
        case 'link': {
          const dest = linkTarget(t);
          if (dest) {
            const link = node(parent, 'a');
            link.href = dest.href;
            link.target = '_blank';
            link.rel = 'noopener noreferrer nofollow';
            link.textContent = t.text || dest.href;
            if (dest.suffix) node(parent, 'small').textContent = dest.suffix;
          } else parent.append(t.text);
          break;
        }
        case 'code': node(node(parent, 'pre'), 'code').textContent = t.text; break;
        case 'codespan': node(parent, 'code').textContent = t.text; break;
        case 'text':
          if (t.tokens) append(parent, t.tokens);
          else parent.append(t.text);
          break;
        case 'image': parent.append(t.text || '▧'); break;
        default: parent.append(t.text || '');
      }
    }
  }
  const text = preview ? redact(source.trim()).replaceAll('@', '＠') : source;
  append(fragment, tokenize(text));
  target.replaceChildren(fragment);
}

function format(editor, action, t) {
  const value = editor.value;
  let start = editor.selectionStart, end = editor.selectionEnd;
  const prefixes = { heading: '### ', quote: '> ', bullet: '- ', ordered: '1. ', task: '- [ ] ' };
  const marks = { bold: '**', italic: '*', strike: '~~' };
  let before = '', after = '', selected = value.slice(start, end);
  if (Object.hasOwn(prefixes, action)) {
    start = value.slice(0, start).lastIndexOf('\n') + 1;
    if (end > start && value[end - 1] === '\n') end--;
    end = value.indexOf('\n', end);
    if (end < 0) end = value.length;
    const lines = value.slice(start, end).split('\n');
    const prefix = (i) => action === 'ordered' ? (i + 1) + '. ' : prefixes[action];
    const remove = lines.every((line, i) => line.startsWith(prefix(i)));
    selected = lines.map((line, i) => remove ? line.slice(prefix(i).length) : prefix(i) + line).join('\n');
    if (lines.length === 1 && !lines[0]) { before = selected; selected = ''; }
  } else if (action === 'link') {
    if (/^https:\/\/\S+$/i.test(selected)) {
      before = '[';
      after = '](' + selected + ')';
      selected = t('linkText');
    } else {
      before = '[' + (selected || t('linkText')) + '](';
      selected = 'https://';
      after = ')';
    }
  } else if (action === 'fence' || (action === 'inlineCode' && selected.includes('\n'))) {
    const fence = ticks(selected, 3);
    before = (start && value[start - 1] !== '\n' ? '\n' : '') + fence + '\n';
    after = '\n' + fence + (end < value.length && value[end] !== '\n' ? '\n' : '');
  } else {
    const mark = action === 'inlineCode' ? ticks(selected, 1) : marks[action];
    const padding = action === 'inlineCode' && /^`|`$/.test(selected) ? ' ' : '';
    before = mark + padding;
    after = padding + mark;
    if (start >= before.length && value.slice(start - before.length, start) === before &&
        value.slice(end, end + after.length) === after) {
      start -= before.length;
      end += after.length;
      before = after = '';
    }
  }
  editor.focus();
  const replacement = before + selected + after;
  if (value.length - (end - start) + replacement.length > editor.maxLength) {
    editor.setCustomValidity(t('formatLimit'));
    editor.reportValidity();
    editor.setCustomValidity('');
    return;
  }
  editor.setSelectionRange(start, end);
  // Insert through the editing command where available so Ctrl+Z undoes one tool action.
  if (!document.execCommand?.('insertText', false, replacement)) {
    editor.setRangeText(replacement, start, end);
    editor.dispatchEvent(new Event('input', { bubbles: true }));
  }
  editor.setSelectionRange(start + before.length, start + before.length + selected.length);
}

export function initMarkdown(form, t, label) {
  const editor = form.elements.description;
  const view = form.querySelector('#preview');
  const toggle = form.querySelector('#togglePreview');
  const tools = form.querySelector('#tools');
  function showPreview(on, focus = true) {
    if (on) renderMarkdown(view, editor.value, true);
    else view.replaceChildren();
    editor.hidden = tools.disabled = on;
    view.hidden = !on;
    toggle.setAttribute('aria-pressed', String(on));
    label(toggle, on ? 'edit' : 'preview');
    if (focus) (on ? view : editor).focus({ preventScroll: true });
  }
  toggle.onclick = () => showPreview(view.hidden);
  editor.addEventListener('invalid', () => { if (editor.hidden) showPreview(false); });
  form.addEventListener('reset', () => showPreview(false, false));
  for (const button of tools.querySelectorAll('button')) {
    button.onmousedown = event => event.preventDefault();
    button.onclick = () => format(editor, button.dataset.format, t);
  }
  editor.addEventListener('keydown', event => {
    if (!(event.ctrlKey || event.metaKey) || event.isComposing || event.altKey) return;
    const action = { b: 'bold', i: 'italic', k: 'link' }[event.key.toLowerCase()];
    if (action) {
      event.preventDefault();
      format(editor, action, t);
    }
  });
}
