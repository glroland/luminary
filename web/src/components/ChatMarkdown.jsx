// A deliberately small Markdown renderer for chat replies: paragraphs,
// "-"/"*"/"1." lists, **bold**, *italic* and `code`. It builds React
// elements (never an HTML string), so model output can't inject markup.
// While a reply is streaming, an unclosed marker simply shows as text
// until its closing half arrives.

const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*)/g;

function renderInline(text, keyPrefix) {
  return text.split(INLINE).map((part, i) => {
    const key = `${keyPrefix}-${i}`;
    if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) {
      return <strong key={key}>{part.slice(2, -2)}</strong>;
    }
    if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) {
      return <code key={key}>{part.slice(1, -1)}</code>;
    }
    if (part.length > 2 && part.startsWith("*") && part.endsWith("*")) {
      return <em key={key}>{part.slice(1, -1)}</em>;
    }
    return part;
  });
}

const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;

export function parseBlocks(text) {
  const blocks = [];
  let current = null;
  const flush = () => {
    if (current) blocks.push(current);
    current = null;
  };
  for (const line of String(text ?? "").split("\n")) {
    const bullet = BULLET.exec(line);
    const numbered = bullet ? null : NUMBERED.exec(line);
    if (bullet || numbered) {
      const type = bullet ? "ul" : "ol";
      if (!current || current.type !== type) {
        flush();
        current = { type, items: [] };
      }
      current.items.push((bullet || numbered)[1]);
    } else if (line.trim() === "") {
      flush();
    } else if (current && current.type === "p") {
      current.lines.push(line);
    } else {
      flush();
      current = { type: "p", lines: [line] };
    }
  }
  flush();
  return blocks;
}

export default function ChatMarkdown({ text }) {
  return parseBlocks(text).map((block, i) => {
    if (block.type === "p") {
      return (
        <p key={i}>
          {block.lines.map((line, j) => (
            <span key={j}>
              {j > 0 && <br />}
              {renderInline(line, `${i}-${j}`)}
            </span>
          ))}
        </p>
      );
    }
    const List = block.type;
    return (
      <List key={i}>
        {block.items.map((item, j) => (
          <li key={j}>{renderInline(item, `${i}-${j}`)}</li>
        ))}
      </List>
    );
  });
}
