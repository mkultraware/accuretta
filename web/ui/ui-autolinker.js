/* SPDX-License-Identifier: AGPL-3.0-only */
/* Links in the chat. An address in the text shows its site and a small arrow; the rest of the
   address stays in the text at no size (.chat-link-rest), so selecting and copying gives all of it.
   No site icons: asking another server for them would tell it which sites are in your chats. */
window.Acc = window.Acc || {};
window.Acc.sections = window.Acc.sections || {};
window.Acc.sections["autolinker"] = () => {
  // Trailing punctuation stripped from auto-detected URLs so a sentence-ending
  // period isn't part of the link, unless it is balanced inside the URL
  // (`https://en.wikipedia.org/wiki/Foo_(bar)` keeps its paren).
  const URL_TRAIL_PUNCT = /[)\]\}>"',.;:!?]+$/;
  function trimTrailingPunct(url) {
    let u = url;
    while (URL_TRAIL_PUNCT.test(u)) {
      const last = u.slice(-1);
      // keep one paren if it has a matching opener inside the URL
      if (last === ")" && (u.match(/\(/g) || []).length >= (u.match(/\)/g) || []).length) break;
      if (last === "]" && (u.match(/\[/g) || []).length >= (u.match(/\]/g) || []).length) break;
      u = u.slice(0, -1);
      if (!u) break;
    }
    return u;
  }
  // The site as it is written, or where the browser would really go when the address
  // is written to look like another one (https://a.com@b.com/ opens b.com).
  function siteOf(url) {
    const written = /^https?:\/\/(?:www\.)?([\w.\u00df-\u00f6\u00f8-\u00ff-]+(?::\d+)?)(?=[\/?#]|$)/i.exec(url);
    if (written) return written[1];
    try { return new URL(url.replace(/&amp;/g, "&")).host.replace(/^www\./, ""); } catch { return ""; }
  }
  // url and label are parts of the escaped text already: escaping them again would show "&amp;".
  function buildLinkAnchor(url, label) {
    const site = siteOf(url), at = url.toLowerCase().indexOf(site.toLowerCase());
    const rest = part => part ? `<span class="chat-link-rest">${part}</span>` : "";
    const words = label == null && site && at >= 0
      ? `${rest(url.slice(0, at))}<span class="chat-link-text">${site.toLowerCase()}</span>${rest(url.slice(at + site.length))}`
      : `<span class="chat-link-text">${label ?? url}</span>`;
    const safeUrl = url.replace(/"/g, "&quot;");
    // data-link-url drives the lazy hover fetch; OG title/description are not
    // inlined (they'd balloon the bubble).
    return `<a class="chat-link" href="${safeUrl}" target="_blank" rel="noopener noreferrer" data-link-url="${safeUrl}" data-link-host="${site.replace(/:\d+$/, "").toLowerCase()}">${words}</a>`;
  }
  function autolinkChatHtml(html) {
    if (!html) return html;
    // Step 1: markdown links [text](url) — only when the url looks http/https
    // or a bare protocol-less www.* domain (we'll prefix https://).
    html = html.replace(
      /\[([^\]\n]+)\]\(((?:https?:\/\/|www\.)(?:[^\s()]|\([^\s()]*\))+)\)/g,
      (_m, label, url) => {
        if (url.startsWith("www.")) url = "https://" + url;
        // An address as its own label looks like any other address.
        return buildLinkAnchor(trimTrailingPunct(url), /^(?:https?:\/\/|www\.)\S+$/i.test(label) ? null : label);
      }
    );
    // Step 2: bare URLs. The input is escaped user text mixed with our own tags,
    // so a tag-tokenizer split keeps URL matching out of attribute values,
    // <code>, <pre> and existing <a>.
    const parts = html.split(/(<[^>]+>)/g);
    const inSkip = []; // stack of tag names we shouldn't autolink inside
    const SKIP_TAGS = new Set(["a", "code", "pre", "kbd", "samp", "script", "style"]);
    for (let i = 0; i < parts.length; i++) {
      const seg = parts[i];
      if (!seg) continue;
      if (seg.startsWith("<")) {
        const m = /^<\s*(\/?)\s*([a-zA-Z][\w-]*)/.exec(seg);
        if (m) {
          const closing = m[1] === "/";
          const tag = m[2].toLowerCase();
          if (SKIP_TAGS.has(tag)) {
            if (closing) {
              const idx = inSkip.lastIndexOf(tag);
              if (idx >= 0) inSkip.splice(idx, 1);
            } else if (!/\/\s*>$/.test(seg)) {
              // not self-closing — push onto skip stack
              inSkip.push(tag);
            }
          }
        }
        continue;
      }
      if (inSkip.length) continue;
      // bare URL pass: http(s)://… and www.x.y…
      parts[i] = seg.replace(
        /\b((?:https?:\/\/|www\.)[^\s<>()\[\]"']+(?:\([^\s<>()\[\]"']*\)[^\s<>()\[\]"']*)*)/g,
        (_m, raw) => {
          // It ends at a quote or bracket, which arrive escaped, and before the sentence's own comma or full stop.
          const url = trimTrailingPunct(raw.split(/&(?:quot|#39|lt|gt);/)[0]);
          if (!/^(?:https?:\/\/|www\.)./.test(url)) return raw;
          return buildLinkAnchor(url.startsWith("www.") ? "https://" + url : url) + raw.slice(url.length);
        }
      );
    }
    return parts.join("");
  }
  return { autolinkChatHtml };
};
