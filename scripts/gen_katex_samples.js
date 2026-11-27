// 生成 KaTeX 的真实输出样本，供服务端 bleach 白名单校准。
// 用法：node scripts/gen_katex_samples.js <katex-dist-dir> <输出文件>
// 之所以要真实样本：白名单凭空写会 strip 掉 svg / semantics / annotation，或反过来
// 禁止 style 导致公式错位。必须用 renderToString 的实际输出做校准。
const fs = require("fs");
const path = require("path");

const katexDir = process.argv[2];
const outFile = process.argv[3];
if (!katexDir || !outFile) {
  console.error("用法: node gen_katex_samples.js <katex-dist-dir> <output.json>");
  process.exit(2);
}

const katex = require(path.join(katexDir, "katex.js"));

const CASES = [
  ["frac", "\\frac{a}{b}"],
  ["sqrt", "x^{2}+\\sqrt{3}"],
  ["matrix", "\\begin{matrix}1&2\\\\3&4\\end{matrix}"],
  ["pmatrix", "\\begin{pmatrix}1&2\\\\3&4\\end{pmatrix}"],
  ["sum", "\\sum_{i=1}^{n} i"],
  ["frac_nested", "\\frac{x+1}{\\sqrt{x^{2}-1}}"],
  ["integral", "\\int_{0}^{\\infty} e^{-x^{2}}\\,dx"],
  ["chinese_mixed", "\\text{解：}x^{2}-3x+2=0"],
];

// 这些 style 属性承载的是排版几何量，清洗后若丢失会导致错位
const KEEP_STYLE = ["height:", "vertical-align:", "top:", "margin-right:", "min-width:"];

const out = {};
for (const [key, latex] of CASES) {
  const html = katex.renderToString(latex, {
    throwOnError: true,
    strict: "ignore",
  });
  const tags = [...new Set((html.match(/<([a-zA-Z]+)/g) || []).map((t) => t.slice(1)))].sort();
  const styles = (html.match(/style="([^"]*)"/g) || []).map((s) => s.slice(7, -1));
  const allStyleText = styles.join(";");
  const requiredStyles = KEEP_STYLE.filter((p) => allStyleText.includes(p));

  out[key] = {
    latex,
    html,
    tags,
    required_tags: tags.filter((t) => !["br"].includes(t)),
    required_styles: requiredStyles,
    style_count: styles.length,
  };
}

fs.mkdirSync(path.dirname(outFile), { recursive: true });
fs.writeFileSync(outFile, JSON.stringify(out, null, 1), "utf8");

console.log(`已生成 ${Object.keys(out).length} 个样本 -> ${outFile}`);
for (const [k, v] of Object.entries(out)) {
  console.log(`  ${k.padEnd(14)} len=${String(v.html.length).padStart(5)} ` +
              `tags=${v.tags.length} styles=${v.style_count}`);
}
