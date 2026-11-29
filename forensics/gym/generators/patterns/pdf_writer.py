"""Zero-dependency PDF, Cortea HTML, and metadata-prefixed CSV document renderers.

Overview:
    Renders PBC supporting documents and corporate record files in PDF (``.pdf``),
    HTML (``.html``), and metadata-prefixed CSV (``.csv``) formats matching the
    container structure, stylesheets, markup, and line endings of the Cortea
    environment.

Use Cases:
    - Generating readable PDFs extractable by ``pypdf.PdfReader`` with zero C/binary
      dependencies.
    - Generating per-family Cortea HTML documents (ERP exports, mono stores logs,
      correspondence threads, HR files, commercial invoices/POs/claims, contracts,
      wire advices, bank payment slips, expense receipts, and registrar extracts).
    - Generating metadata-prefixed CSV files with LF (corporate ``records/``) or
      CRLF (PBC ``documents/``) line endings.
"""

from __future__ import annotations

import csv
import html
import io
import re
from collections.abc import Sequence

SHARED_TOP_CSS: str = """/* Shared components. Family-specific rules live in each template's <style>. */
@page{
  margin:50pt 52pt 60pt;
  @bottom-center{content:element(pfoot);width:100%;vertical-align:bottom;padding-bottom:22pt}
  @top-left{content:element(rh);vertical-align:bottom;padding-bottom:10pt}
  @top-right{content:element(rn);vertical-align:bottom;padding-bottom:10pt}
}
@page :first{ @top-left{content:none} @top-right{content:none} }
:root{--ink:#1c1e21;--mut:#676c74;--rule:#d3d6db;--mf:"IBM Plex Mono",Menlo,Consolas,"Liberation Mono","Courier New",monospace}
html{font-family:var(--bf);font-size:9pt;line-height:1.42;color:var(--ink);
  font-variant-numeric:lining-nums tabular-nums;font-kerning:normal}
body{margin:0;overflow-wrap:break-word}
h1,h2,h3{font-family:var(--hf);font-weight:var(--hw);margin:0;line-height:1.15}
p{margin:0 0 6pt}
.pfoot{position:running(pfoot)}
.pfrow{width:100%;border-collapse:collapse}
.pfrow td{padding:0;vertical-align:bottom}
.pf{font-size:5.6pt;color:#a3a6ab;letter-spacing:.02em;white-space:nowrap;text-align:left}
.pn{font-size:6.6pt;color:#777b82;text-align:right;white-space:nowrap}
.pg::after{content:counter(page)} .pgs::after{content:counter(pages)}
.lf{font-size:6.4pt;color:#777b82;text-align:center;line-height:1.35;border-top:.4pt solid var(--rule);padding-top:5pt;margin-bottom:7pt}
.rh{position:running(rh);font-size:7pt;color:#777b82}
.rn{position:running(rn);font-size:7pt;color:#777b82;text-align:right}
.lb{font-size:6.6pt;text-transform:uppercase;letter-spacing:.07em;color:var(--mut);font-weight:600;margin-bottom:2pt}
.mark{display:block}

/* logo lockup */
.lockup{flex:0 1 auto}
.band>.lockup,.top>.lockup,.hd>.lockup,.crumb>.lockup{max-width:66%}
.lk-row{display:table}
.lk-mark{display:table-cell;vertical-align:middle;padding-right:9pt}
.lk-text{display:table-cell;vertical-align:middle}
.lk-name{font-family:var(--hf);font-weight:var(--hw);font-size:15pt;line-height:1.1;color:var(--p)}
.n-l .lk-name{font-size:12pt} .n-xl .lk-name{font-size:9.6pt}
.lk-tag{font-size:7pt;color:var(--mut);letter-spacing:.03em;margin-top:2pt}
.lockup.inv .lk-name,.lockup.inv .lk-tag{color:#fff}
.lk-wordmark .lk-name{letter-spacing:.01em}
.b1 .lk-wordmark .lk-name,.b3 .lk-monogram_outline .lk-name{text-transform:uppercase;letter-spacing:.09em;font-size:12.5pt}
.b1 .n-l.lk-wordmark .lk-name,.b3 .n-l.lk-monogram_outline .lk-name{font-size:10pt}
.b1 .n-xl.lk-wordmark .lk-name,.b3 .n-xl.lk-monogram_outline .lk-name{font-size:8pt}

.addr{font-size:8.2pt;line-height:1.45}
.addr .a-name{font-weight:600;font-size:9.4pt}
.addr.small{font-size:7.4pt;color:var(--mut)}
.addr .a-tag{color:var(--mut);font-size:.92em}

/* label / value */
table.kv{border-collapse:collapse;font-size:8.6pt}
table.kv th{text-align:left;font-weight:400;color:var(--mut);padding:1.6pt 12pt 1.6pt 0;vertical-align:top;white-space:nowrap}
table.kv td{padding:1.6pt 0;vertical-align:top}
table.kv td.nw{white-space:nowrap}
table.kv.wide{width:100%} table.kv.wide th{width:30%;white-space:normal}
table.kv.ruled th,table.kv.ruled td{border-bottom:.4pt solid var(--rule);padding-top:4pt;padding-bottom:4pt}
.cells{display:grid;gap:9pt 14pt}
.c2{grid-template-columns:repeat(2,1fr)} .c3{grid-template-columns:repeat(3,1fr)} .c4{grid-template-columns:repeat(4,1fr)}
.cell{min-width:0}
.cell .vl{font-size:9pt}
.vl,table.kv td,p,.lk-name,h1,h3{overflow-wrap:anywhere}

/* line tables */
table.lines{width:100%;border-collapse:collapse;margin-top:14pt;font-size:8.5pt}
table.lines th{font-weight:600;font-size:7pt;text-transform:uppercase;letter-spacing:.05em;text-align:left;padding:5pt 7pt;vertical-align:bottom}
table.lines td{padding:4.6pt 7pt;vertical-align:top}
table.lines tr{break-inside:avoid}
table.lines tr.total td{font-weight:700;border-top:.8pt solid var(--ink)}
.r{text-align:right!important} .nw{white-space:nowrap} .wrap{overflow-wrap:anywhere}
.detail{color:var(--mut);font-size:7.5pt;margin-top:1.5pt;white-space:normal}
.tbl-filled thead th{background:var(--p);color:#fff}
.tbl-filled tbody td{border-bottom:.5pt solid var(--rule)}
.tbl-ruled thead th{border-top:1.1pt solid var(--ink);border-bottom:.6pt solid var(--ink)}
.tbl-ruled tbody td{border-bottom:.4pt solid var(--rule)}
.tbl-zebra thead th{background:var(--t);color:var(--p);border-bottom:.9pt solid var(--p)}
.tbl-zebra tbody tr:nth-child(even) td{background:#f6f7f8}
.tbl-zebra tbody tr:last-child td{border-bottom:.5pt solid var(--rule)}
.tbl-minimal thead th{color:var(--mut);border-bottom:.7pt solid var(--ink);padding-left:0}
.tbl-minimal tbody td{border-bottom:.3pt solid var(--rule);padding-left:0}
.tbl-minimal th.r,.tbl-minimal td.r{padding-right:12pt;padding-left:7pt}
.tbl-minimal th.r:last-child,.tbl-minimal td.r:last-child{padding-right:0}
.tbl-grid th,.tbl-grid td{border:.5pt solid #6f747b}
.tbl-grid thead th{background:#ececee}

table.totals{margin:9pt 0 0 auto;min-width:42%;max-width:70%;border-collapse:collapse;font-size:8.8pt}
table.totals th{text-align:left;font-weight:400;color:var(--mut);padding:3pt 14pt 3pt 7pt}
table.totals td{text-align:right;white-space:nowrap;padding:3pt 7pt}
table.totals tr.grand th,table.totals tr.grand td{font-weight:700;color:var(--ink);font-size:10.4pt;border-top:1pt solid var(--ink);padding-top:6pt}

.sec{margin-top:15pt}
.sec h3{font-size:9.6pt;color:var(--p);margin-bottom:5pt;break-after:avoid}
.sec table.lines{margin-top:6pt}
.intro{color:#33363b}
.fnote{margin-top:18pt;padding-top:7pt;border-top:.5pt solid var(--rule);font-size:7.6pt;color:var(--mut)}

/* signatures, stamps, pen notes */
.signoff{display:flex;gap:34pt;margin-top:26pt;break-inside:avoid}
.sig{min-width:150pt;max-width:230pt}
.pen{font-family:Caveat,"Bradley Hand","Segoe Script","Comic Sans MS",cursive,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;line-height:1;transform-origin:left bottom;white-space:nowrap;margin-bottom:-3pt;padding-top:6pt}
.sig-line{border-top:.6pt solid var(--ink);margin-top:2pt}
.sig-name{font-size:8.4pt;font-weight:600;margin-top:3pt}
.sig-role{font-size:7.6pt;color:var(--mut)}
.scribble{font-family:Caveat,"Bradley Hand","Segoe Script","Comic Sans MS",cursive,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:15pt;line-height:1.05;margin-top:16pt;max-width:46%;transform-origin:left top}
.stamp-anchor{position:relative;height:0}
.stamp{position:absolute;white-space:nowrap;border:2.2pt solid;border-radius:4pt;padding:4pt 11pt 3pt;text-align:center;opacity:.72;font-family:"Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;line-height:1.1}
.stamp.round{border-radius:50%;padding:15pt 13pt;border-style:double;border-width:3.6pt}
.st-text{font-weight:800;font-size:21pt;letter-spacing:.08em;text-transform:uppercase}
.stamp.round .st-text{font-size:14pt}
.st-date{font-weight:600;font-size:9.5pt;letter-spacing:.06em;border-top:1pt solid;margin-top:2pt;padding-top:2pt}
.st-line{font-size:7.5pt;font-weight:600}"""

def _screen_css(width_pt: str = "527.59pt") -> str:
    return (
        "\n@media screen{html{background:#e9e9ec}\n"
        f"body{{width:{width_pt};box-sizing:border-box;margin:20pt auto;padding:50pt 52pt 30pt;background:#fff;display:flex;flex-direction:column;position:relative;overflow:hidden}}\n"
        "body>*{flex:none}.pfoot{order:99;margin-top:36pt}.pn,.rh,.rn{display:none}\n"
        "/* layouts that sit in a print page margin have no page here: bring them back onto the sheet */\n"
        ".v-sidebar .sb-bg{display:none}.v-sidebar .sb{position:static;order:-1;width:auto;margin:0 0 20pt;padding:14pt 16pt;background:var(--t)}\n"
        ".frame{left:16pt;right:16pt;top:16pt;bottom:16pt;height:auto}.stripe{left:0;top:0;height:100%}}\n"
    )


_CO_ROOT = (
    ':root{--p:#a8431f;--a:#2f4858;--t:#f8efe9;--hf:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;'
    '--bf:"Source Serif 4",Georgia,Cambria,"Times New Roman",serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;--hw:500;--r:0pt}\n'
)

_FAMILY_CSS: dict[str, str] = {
    "erp_form": (
        _CO_ROOT
        + "@page{size:527.59pt 682.76pt}\n"
        'html{font-family:"Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:9pt;line-height:1.35}\n'
        ".hd{display:flex;justify-content:space-between;align-items:flex-end;gap:20pt;padding-bottom:5pt;border-bottom:2pt solid var(--ink)}\n"
        ".hd .co{font-weight:700;font-size:10pt;text-transform:uppercase;letter-spacing:.05em;flex:none;max-width:62%}\n"
        ".hd .run{font-size:7.2pt;color:var(--mut);text-align:right}\n"
        ".hd .run span{margin-left:12pt;white-space:nowrap;display:inline-block}\n"
        ".legal{font-size:7.4pt;color:var(--mut);margin-top:3pt}\n"
        ".tb{display:flex;justify-content:space-between;align-items:stretch;margin-top:12pt;border:.8pt solid var(--ink)}\n"
        'h1{font-family:"Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-weight:700;font-size:14pt;text-transform:uppercase;letter-spacing:.05em;padding:8pt 11pt;flex:1}\n'
        ".tb .ref{border-left:.8pt solid var(--ink);padding:5pt 11pt;min-width:120pt}\n"
        '.tb .ref .vl{font-family:var(--mf),Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-weight:700;font-size:9.6pt}\n'
        ".fx{display:flex;flex-wrap:wrap;border-left:.8pt solid var(--ink)}\n"
        ".fx .cell{flex:1 1 30%;border-right:.8pt solid var(--ink);border-bottom:.8pt solid var(--ink);padding:5pt 10pt 7pt}\n"
        ".fx .cell.widec{flex-basis:60%}\n"
        '.fx .vl{font-size:10pt;font-family:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif}\n'
        "table.lines{margin-top:12pt;font-size:8.6pt}\n"
        'table.lines td{font-family:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:8.2pt}\n'
        "table.totals{border:.5pt solid #6f747b;border-top:0;margin-top:0}\n"
        "table.totals tr.grand th,table.totals tr.grand td{background:#ececee;border-top:.5pt solid #6f747b;font-size:9.4pt;padding:4pt 7pt}\n"
        ".appr{display:flex;margin-top:18pt;border:.8pt solid var(--ink);break-inside:avoid}\n"
        ".appr>div{flex:1;border-left:.8pt solid var(--ink);padding:5pt 10pt 8pt;min-height:34pt}\n"
        ".appr>div:first-child{border-left:0}\n"
        '.appr .vl{font-family:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:9.4pt;margin-top:9pt}\n'
        '.sec h3{font-family:"Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;color:var(--ink);text-transform:uppercase;letter-spacing:.06em;font-size:9pt;background:#ececee;padding:3pt 10pt;border:.8pt solid var(--ink);margin-bottom:0}\n'
        ".sec .fx{border-top:0} .sec table.lines{margin-top:0}\n"
        '.body p{margin:8pt 0;font-family:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:8.8pt}\n'
        + _screen_css("527.59pt")
    ),
    "erp_mono": (
        _CO_ROOT
        + "@page{size:612.0pt 792.0pt}\n"
        'html{font-family:var(--mf),Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:8.3pt;line-height:1.45;color:#16181b}\n'
        "@page{margin:44pt 46pt 58pt}\n"
        ".pn{display:none}\n"
        ".hd{display:flex;justify-content:space-between;gap:20pt}\n"
        ".hd .co{font-weight:700;text-transform:uppercase;letter-spacing:.03em}\n"
        'h1{font-family:var(--mf),Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:9.6pt;font-weight:700;text-transform:uppercase;letter-spacing:.06em;margin-top:2pt}\n'
        ".run{margin-top:2pt}\n"
        ".run span{margin-right:18pt;white-space:nowrap;display:inline-block}\n"
        ".eq{border-top:.9pt solid #16181b;border-bottom:.9pt solid #16181b;height:1.6pt;margin:7pt 0 9pt}\n"
        ".dash{border-top:.7pt dashed #16181b;margin:8pt 0}\n"
        ".kvm>div{display:flex} .kvm .k{flex:none;white-space:pre;color:#16181b} .kvm .dots{color:#8a8e94} .kvm b{padding-left:6pt;min-width:0;overflow-wrap:anywhere}\n"
        "table.lines{font-size:7.7pt;margin-top:10pt}\n"
        "table.lines th{font-size:7.4pt;letter-spacing:.02em;border-top:.7pt dashed #16181b;border-bottom:.7pt dashed #16181b;padding:3pt 6pt}\n"
        "table.lines td{padding:2pt 6pt}\n"
        "table.lines tbody tr:last-child td{border-bottom:.7pt dashed #16181b;padding-bottom:4pt}\n"
        "table.totals{font-size:7.9pt} table.totals th{color:#16181b}\n"
        "table.totals tr.grand th,table.totals tr.grand td{font-size:7.9pt;border-top:0;border-bottom:2.4pt double #16181b;padding-top:3pt}\n"
        '.sec h3{font-family:var(--mf),Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:7.9pt;color:#16181b;text-transform:uppercase}\n'
        '.sec h3::before{content:"** "} .sec h3::after{content:" **"}\n'
        '.rh,.rn{font-family:var(--mf),Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:7.4pt;color:#16181b}\n'
        + _screen_css("612.0pt")
    ),
    "hr_form": (
        _CO_ROOT
        + "@page{size:612.0pt 792.0pt}\n"
        'html{font-family:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:9pt}\n'
        ".hd{display:flex;justify-content:space-between;align-items:flex-start;gap:20pt}\n"
        ".hd .co{font-weight:600;font-size:10pt}\n"
        'h1{font-family:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-weight:600;font-size:16pt;margin-top:14pt;padding-bottom:6pt;border-bottom:2pt solid var(--ink)}\n'
        '.ref{font-family:var(--mf),Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:8pt;text-align:right}\n'
        ".intro{margin-top:8pt;font-size:8.2pt;color:var(--mut)}\n"
        "table.kv{width:100%;margin-top:10pt;font-size:9.2pt;border-top:.6pt solid var(--ink)}\n"
        "table.kv th{width:32%;white-space:normal;color:var(--ink);font-size:7.2pt;text-transform:uppercase;letter-spacing:.06em;font-weight:600;background:#f1f2f3;padding:6pt 9pt;border-right:.6pt solid var(--ink)}\n"
        "table.kv td{padding:5pt 9pt} table.kv th,table.kv td{border-bottom:.6pt solid var(--ink)}\n"
        "table.kv{border-left:.6pt solid var(--ink);border-right:.6pt solid var(--ink)}\n"
        '.sec h3{color:var(--ink);font-family:"IBM Plex Sans","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:9pt;text-transform:uppercase;letter-spacing:.06em}\n'
        + _screen_css("612.0pt")
    ),
    "mail_thread": (
        _CO_ROOT
        + "@page{size:527.59pt 682.76pt}\n"
        ".pn{font-size:7pt}\n"
        'html{font-family:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:9.4pt;line-height:1.5}\n'
        ".bar{display:flex;justify-content:space-between;align-items:center;gap:20pt;padding-bottom:8pt;border-bottom:.6pt solid #c9ccd1;font-size:8pt;color:var(--mut)}\n"
        ".bar b{font-size:11pt;color:#444;font-weight:600}\n"
        'h1{font-family:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-weight:500;font-size:15pt;margin:16pt 0 4pt}\n'
        ".thread{font-size:8pt;color:var(--mut);padding-bottom:10pt;border-bottom:.6pt solid #c9ccd1}\n"
        ".msg{padding:12pt 0 12pt;border-bottom:.6pt solid #dfe1e4}\n"
        ".mh{display:flex;justify-content:space-between;gap:16pt;align-items:baseline;break-inside:avoid}\n"
        ".mh .f{font-weight:700;font-size:9.6pt}\n"
        ".mh .d{font-size:7.8pt;color:var(--mut);white-space:nowrap}\n"
        ".to{font-size:7.8pt;color:var(--mut);margin-bottom:8pt}\n"
        ".subj{font-size:8.4pt;color:#444;margin-bottom:6pt;font-weight:600}\n"
        ".b p{margin-bottom:7pt}\n"
        ".att{font-size:8pt;color:var(--mut);margin-top:4pt}\n"
        + _screen_css("527.59pt")
    ),
    "commercial_classic": (
        _CO_ROOT
        + "@page{size:527.59pt 682.76pt}\n"
        ".top{display:flex;justify-content:space-between;align-items:flex-start;gap:24pt;padding-bottom:14pt;border-bottom:1.4pt solid var(--p)}\n"
        ".top .from{max-width:60%;flex:none}\n"
        ".top .addr{margin-top:8pt}\n"
        ".ttl{text-align:right}\n"
        ".ttl h1{font-size:23pt;color:var(--p);letter-spacing:.01em}\n"
        ".ttl table.kv{margin:7pt 0 0 auto} .ttl table.kv td{text-align:right;font-weight:600}\n"
        ".parties{display:flex;gap:26pt;margin-top:18pt}\n"
        ".parties>div{flex:1}\n"
        ".parties>div.pf-fields{flex:1.25}\n"
        ".intro-wrap{margin-top:14pt}\n"
        + _screen_css("527.59pt")
    ),
    "commercial_sidebar_inv": (
        ':root{--p:#7a1f2b;--a:#b08d57;--t:#f6eeee;--hf:"Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;'
        '--bf:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;--hw:700;--r:0pt}\n'
        "@page{size:527.59pt 682.76pt}\n"
        "@page :first{margin-left:186pt}\n"
        ".sb-bg{position:absolute;left:-186pt;top:-50pt;width:160pt;height:900pt;background:var(--t)}\n"
        ".sb{position:absolute;left:-166pt;top:0;width:122pt}\n"
        "table.lines th,table.lines td{padding-left:5pt;padding-right:5pt}\n"
        ".sb .lk-row,.sb .lk-mark,.sb .lk-text{display:block} .sb .lk-text{margin-top:10pt}\n"
        ".sb .lk-name{font-size:12.5pt} .sb .n-l .lk-name{font-size:10.5pt} .sb .n-xl .lk-name{font-size:8.6pt}\n"
        ".sb .addr{margin-top:12pt;font-size:7.6pt}\n"
        ".sb .blk{margin-top:16pt;padding-top:10pt;border-top:.6pt solid var(--p)}\n"
        ".sb .cell{margin-bottom:8pt} .sb .cell .vl{font-size:8.4pt}\n"
        "h1{font-size:27pt;color:var(--p)}\n"
        ".under{margin-top:6pt;font-size:9.4pt;color:var(--mut)} .under b{color:var(--ink);font-weight:600}\n"
        ".parties{display:flex;gap:26pt;margin-top:22pt} .parties>div{flex:1}\n"
        ".intro-wrap{margin-top:14pt}\n"
        + _screen_css("527.59pt")
    ),
    "contract": (
        _CO_ROOT
        + "@page{size:527.59pt 682.76pt}\n"
        ".sec h3{break-after:avoid}\n"
        ".signoff{margin-top:34pt;gap:40pt} .sig{flex:1;max-width:none}\n"
        "html{font-size:9.4pt;line-height:1.52}\n"
        "@page{margin-left:60pt}\n"
        ".hd{display:flex;justify-content:space-between;align-items:center;gap:20pt;padding-bottom:10pt;border-bottom:.6pt solid var(--rule)}\n"
        ".hd .num{font-size:8pt;color:var(--mut);text-align:right}\n"
        "h1{font-size:22pt;color:var(--p);margin-top:26pt;line-height:1.12}\n"
        ".cols{display:flex;gap:18pt;margin-top:22pt;padding:12pt 14pt;background:var(--t);border-radius:var(--r)}\n"
        ".cols>div{flex:1}\n"
        ".sec{margin-top:16pt;padding-left:0}\n"
        ".sec h3{font-size:10.4pt;color:var(--ink)}\n"
        + _screen_css("527.59pt")
    ),
    "payment_advice": (
        _CO_ROOT
        + "@page{size:527.59pt 682.76pt}\n"
        ".top{display:flex;justify-content:space-between;align-items:center;gap:20pt;padding-bottom:12pt;border-bottom:2pt solid var(--p)}\n"
        ".top .addr{text-align:right}\n"
        "h1{font-size:19pt;margin-top:30pt;color:var(--ink)}\n"
        ".under{color:var(--mut);margin-top:5pt;font-size:9.4pt} .under b{color:var(--ink);font-weight:600}\n"
        ".hero{display:flex;justify-content:space-between;align-items:center;gap:20pt;background:var(--t);border-left:4pt solid var(--p);border-radius:0 var(--r) var(--r) 0;padding:15pt 18pt;margin-top:22pt}\n"
        ".hero .big{font-family:var(--hf);font-weight:var(--hw);font-size:22pt;color:var(--p);line-height:1.1}\n"
        ".pill{display:inline-block;border:1pt solid var(--p);color:var(--p);border-radius:20pt;padding:3pt 11pt;font-size:8pt;font-weight:600;letter-spacing:.04em;max-width:200pt}\n"
        ".grid2{display:flex;gap:34pt;margin-top:22pt} .grid2>div{flex:1}\n"
        "table.kv.wide th{width:42%}\n"
        + _screen_css("527.59pt")
    ),
    "payment_slip": (
        ':root{--p:#1f3a5f;--a:#c8963e;--t:#eef2f7;--hf:"Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;'
        '--bf:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;--hw:700;--r:2pt}\n'
        "@page{size:612.0pt 792.0pt}\n"
        "@page{size:A5;margin:30pt 30pt 46pt}\n"
        "html{font-size:8.8pt}\n"
        ".frame{border:.8pt solid var(--rule);border-radius:calc(var(--r) + 3pt);padding:22pt 24pt 20pt}\n"
        ".lockup{max-width:none} .lk-row{margin:0 auto}\n"
        "h1{text-align:center;font-size:9pt;text-transform:uppercase;letter-spacing:.18em;color:var(--mut);margin-top:16pt;font-weight:600}\n"
        ".big{text-align:center;font-family:var(--hf);font-weight:var(--hw);font-size:24pt;margin-top:8pt;line-height:1.1}\n"
        ".biglb{text-align:center;color:var(--mut);font-size:7.6pt;margin-top:3pt}\n"
        ".pillwrap{text-align:center;margin-top:10pt}\n"
        ".pill{display:inline-block;background:var(--p);color:#fff;border-radius:20pt;padding:3pt 12pt;font-size:7.6pt;font-weight:600;letter-spacing:.05em}\n"
        ".cut{border-top:1pt dashed var(--rule);margin:18pt -24pt 14pt}\n"
        "table.kv{width:100%} table.kv td{text-align:right;font-weight:600} table.kv th,table.kv td{padding:3.4pt 0;border-bottom:.3pt dotted #b5b8bd}\n"
        ".bankaddr{text-align:center;margin-top:14pt}\n"
        + _screen_css("612.0pt")
    ),
    "receipt_slip": (
        ':root{--p:#2447b3;--a:#19a5a5;--t:#edf1fb;--hf:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;'
        '--bf:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;--hw:700;--r:8pt}\n'
        "@page{size:612.0pt 792.0pt}\n"
        "@page{size:232pt 2400pt;margin:16pt 13pt 14pt;\n"
        "  @bottom-center{content:none} @top-left{content:none} @top-right{content:none}}\n"
        ".pfoot{display:none}\n"
        "html{color:#1d1d1f;line-height:1.32}\n"
        ".c{text-align:center}\n"
        ".name{font-weight:700;text-transform:uppercase;letter-spacing:.04em}\n"
        ".dash{border-top:1pt dashed #1d1d1f;margin:7pt 0}\n"
        "table{width:100%;border-collapse:collapse}\n"
        "td{padding:1.2pt 0;vertical-align:top} td.a{text-align:right;white-space:nowrap;padding-left:8pt}\n"
        ".sub{font-size:.88em;padding-left:8pt}\n"
        ".tot td{font-weight:700}\n"
        ".foot{text-align:center;font-size:5pt;color:#9b9b9b;margin-top:10pt;letter-spacing:.02em}\n"
        'html{font-family:"Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:8.6pt}\n'
        ".name{font-size:14pt;font-weight:800;letter-spacing:.01em;margin:5pt 0 3pt;line-height:1.1}\n"
        ".ttl{font-weight:700;letter-spacing:.2em;text-transform:uppercase;font-size:8pt;margin:2pt 0}\n"
        ".dash{border-top:.8pt solid #1d1d1f}\n"
        ".tot.grand td{font-size:13pt;padding:4pt 0;border-top:.8pt solid #1d1d1f;border-bottom:.8pt solid #1d1d1f}\n"
        ".mark{margin:0 auto}\n"
        + _screen_css("612.0pt")
    ),
    "registry_cert": (
        ':root{--p:#1f3a5f;--a:#c8963e;--t:#eef2f7;--hf:"Source Serif 4",Georgia,Cambria,"Times New Roman",serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;'
        '--bf:"Source Serif 4",Georgia,Cambria,"Times New Roman",serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;--hw:600;--r:0pt}\n'
        "@page{size:566.67pt 733.33pt}\n"
        'html{font-family:"Source Serif 4",Georgia,Cambria,"Times New Roman",serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:9.6pt}\n'
        ".cert{margin-top:26pt;break-inside:avoid}\n"
        '.micro{font-family:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:3.2pt;letter-spacing:.08em;text-transform:uppercase;color:var(--p);white-space:nowrap;overflow:hidden;line-height:1.3}\n'
        ".cert-row{display:flex;align-items:center;gap:12pt;border-top:.5pt solid var(--p);border-bottom:.5pt solid var(--p);padding:8pt 2pt;margin:1.5pt 0}\n"
        ".cert-text{flex:1;font-size:7.8pt;line-height:1.4;color:var(--ink)}\n"
        ".cert-name{font-weight:700;text-transform:uppercase;letter-spacing:.08em;font-size:7.6pt}\n"
        ".guil{flex:none}\n"
        "@page{margin:64pt 68pt 66pt;border:none}\n"
        ".frame{position:absolute;left:-36pt;right:-36pt;top:-34pt;height:651.33pt;border:1.6pt solid var(--p);outline:.5pt solid var(--p);outline-offset:-5pt}\n"
        ".head{text-align:center}\n"
        ".head .mark{margin:0 auto}\n"
        '.rname{font-family:"Libre Baskerville",Baskerville,"Palatino Linotype",Georgia,serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:11pt;letter-spacing:.16em;text-transform:uppercase;margin-top:9pt;color:var(--p)}\n'
        ".raddr{font-size:7.6pt;color:var(--mut);margin-top:3pt}\n"
        'h1{font-family:"Libre Baskerville",Baskerville,"Palatino Linotype",Georgia,serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-weight:400;font-size:19pt;margin-top:22pt}\n'
        ".ref{margin-top:6pt;font-size:9pt;color:var(--mut)} .ref b{color:var(--ink);font-weight:600}\n"
        ".orn{width:60pt;border-top:.6pt solid var(--p);margin:14pt auto 0}\n"
        "table.kv{width:100%;margin-top:16pt;font-size:9.6pt}\n"
        'table.kv th{width:36%;white-space:normal;color:var(--ink);font-weight:600;font-family:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-size:7pt;text-transform:uppercase;letter-spacing:.07em;padding-top:6pt}\n'
        "table.kv th,table.kv td{border-bottom:.4pt dotted #8d9096;padding-top:5pt;padding-bottom:5pt}\n"
        '.sec h3{font-family:"Libre Baskerville",Baskerville,"Palatino Linotype",Georgia,serif,Inter,"Helvetica Neue",Helvetica,Arial,sans-serif;font-weight:400;font-size:10.5pt;text-align:center;letter-spacing:.06em;color:var(--ink);text-transform:uppercase;margin-bottom:7pt}\n'
        ".sec table.kv{margin-top:0}\n"
        'table.lines th{font-family:Inter,"Helvetica Neue",Helvetica,Arial,sans-serif}\n'
        + _screen_css("566.67pt")
    ),
}

_REG_SEAL_INNER: str = (
    '<circle cx="20" cy="20" r="19.3" fill="none" stroke="#1f3a5f" stroke-width="1.1"/>'
    '<circle cx="20" cy="20" r="15.2" fill="none" stroke="#1f3a5f" stroke-width="0.7"/>'
    '<line x1="20.00" y1="3.80" x2="20.00" y2="1.40" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="22.11" y1="3.94" x2="22.43" y2="1.56" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="24.19" y1="4.35" x2="24.81" y2="2.03" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="26.20" y1="5.03" x2="27.12" y2="2.82" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="28.10" y1="5.97" x2="29.30" y2="3.89" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="29.86" y1="7.15" x2="31.32" y2="5.24" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="31.46" y1="8.54" x2="33.15" y2="6.85" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="32.85" y1="10.14" x2="34.76" y2="8.68" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="34.03" y1="11.90" x2="36.11" y2="10.70" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="34.97" y1="13.80" x2="37.18" y2="12.88" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="35.65" y1="15.81" x2="37.97" y2="15.19" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="36.06" y1="17.89" x2="38.44" y2="17.57" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="36.20" y1="20.00" x2="38.60" y2="20.00" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="36.06" y1="22.11" x2="38.44" y2="22.43" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="35.65" y1="24.19" x2="37.97" y2="24.81" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="34.97" y1="26.20" x2="37.18" y2="27.12" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="34.03" y1="28.10" x2="36.11" y2="29.30" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="32.85" y1="29.86" x2="34.76" y2="31.32" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="31.46" y1="31.46" x2="33.15" y2="33.15" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="29.86" y1="32.85" x2="31.32" y2="34.76" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="28.10" y1="34.03" x2="29.30" y2="36.11" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="26.20" y1="34.97" x2="27.12" y2="37.18" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="24.19" y1="35.65" x2="24.81" y2="37.97" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="22.11" y1="36.06" x2="22.43" y2="38.44" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="20.00" y1="36.20" x2="20.00" y2="38.60" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="17.89" y1="36.06" x2="17.57" y2="38.44" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="15.81" y1="35.65" x2="15.19" y2="37.97" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="13.80" y1="34.97" x2="12.88" y2="37.18" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="11.90" y1="34.03" x2="10.70" y2="36.11" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="10.14" y1="32.85" x2="8.68" y2="34.76" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="8.54" y1="31.46" x2="6.85" y2="33.15" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="7.15" y1="29.86" x2="5.24" y2="31.32" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="5.97" y1="28.10" x2="3.89" y2="29.30" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="5.03" y1="26.20" x2="2.82" y2="27.12" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="4.35" y1="24.19" x2="2.03" y2="24.81" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="3.94" y1="22.11" x2="1.56" y2="22.43" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="3.80" y1="20.00" x2="1.40" y2="20.00" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="3.94" y1="17.89" x2="1.56" y2="17.57" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="4.35" y1="15.81" x2="2.03" y2="15.19" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="5.03" y1="13.80" x2="2.82" y2="12.88" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="5.97" y1="11.90" x2="3.89" y2="10.70" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="7.15" y1="10.14" x2="5.24" y2="8.68" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="8.54" y1="8.54" x2="6.85" y2="6.85" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="10.14" y1="7.15" x2="8.68" y2="5.24" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="11.90" y1="5.97" x2="10.70" y2="3.89" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="13.80" y1="5.03" x2="12.88" y2="2.82" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="15.81" y1="4.35" x2="15.19" y2="2.03" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<line x1="17.89" y1="3.94" x2="17.57" y2="1.56" stroke="#1f3a5f" stroke-width="0.9"/>'
    '<polygon points="20,8.5 30,14 10,14" fill="#1f3a5f"/>'
    '<rect x="12.2" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
    '<rect x="16.799999999999997" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
    '<rect x="21.4" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
    '<rect x="26.0" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
    '<rect x="10.5" y="25.5" width="19" height="2.2" fill="#1f3a5f"/>'
)

_REG_GUIL_SVG: str = (
    '<svg class="guil" width="170" height="30" viewBox="0 0 170 30">'
    + "".join(
        f'<path d="M{-34.0 + i * 3.4} 15 q 8.5 {26 if i % 2 == 0 else -26} 17 0'
        + " t 17 0" * 12
        + ' " fill="none" stroke="#1f3a5f" stroke-width=".3"/>'
        for i in range(10)
    )
    + "</svg>"
)

_ASCII_TRANSLATION = str.maketrans(
    {
        "–": "-",
        "—": "-",
        "“": '"',
        "”": '"',
        "’": "'",
        "‘": "'",
        "\u00a0": " ",
    }
)


def _pdf_escape(text: str) -> str:
    """Sanitize and escape text for PDF Type1 Helvetica string literals."""
    clean = text.translate(_ASCII_TRANSLATION).encode("latin-1", errors="replace").decode("latin-1")
    return clean.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_pdf_bytes(
    title: str,
    lines: Sequence[str],
    lines_per_page: int = 46,
    pad_target_bytes: int = 0,
) -> bytes:
    """Render plain text lines into a valid, multi-page PDF 1.4 byte stream."""
    all_lines = ([title] if title else []) + [ln for ln in lines]
    if not all_lines:
        all_lines = [title or "Document"]

    pages_lines: list[list[str]] = [
        all_lines[i : i + lines_per_page] for i in range(0, len(all_lines), lines_per_page)
    ]
    num_pages = len(pages_lines)

    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids_refs = " ".join(f"{5 + 2 * i} 0 R" for i in range(num_pages))
    objects.append(f"<< /Type /Pages /Kids [{kids_refs}] /Count {num_pages} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    for p_idx, p_lines in enumerate(pages_lines):
        page_obj_id = 5 + 2 * p_idx
        content_obj_id = page_obj_id + 1
        stream_cmds = ["BT", "/F2 11 Tf", "50 750 Td", "14 TL"]
        for l_idx, raw_line in enumerate(p_lines):
            if p_idx == 0 and l_idx == 0:
                stream_cmds.append(f"({_pdf_escape(raw_line)}) Tj")
                stream_cmds.append("T* /F1 9.5 Tf")
            else:
                if l_idx == 0:
                    stream_cmds.append("/F1 9.5 Tf")
                stream_cmds.append(f"({_pdf_escape(raw_line)}) Tj T*")
        stream_cmds.append(f"(Synthetic challenge record Page {p_idx + 1} of {num_pages}) Tj")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1")

        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {content_obj_id} 0 R >>"
        ).encode("ascii")
        content_dict = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        objects.append(page_dict)
        objects.append(content_dict)

    if pad_target_bytes > 0:
        est_now = sum(len(x) + 32 for x in objects) + 256
        if est_now < pad_target_bytes:
            pad_len = pad_target_bytes - est_now
            filler = ("CorteaArchivalFontMetrics " * ((pad_len // 26) + 2))[:pad_len].encode("ascii")
            pad_obj = (
                f"<< /Type /Metadata /Subtype /XML /Length {len(filler)} >>\nstream\n".encode("ascii")
                + filler
                + b"\nendstream"
            )
            objects.append(pad_obj)

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj_num, obj_body in enumerate(objects, start=1):
        offsets.append(buf.tell())
        buf.write(f"{obj_num} 0 obj\n".encode("ascii"))
        buf.write(obj_body)
        buf.write(b"\nendobj\n")

    xref_pos = buf.tell()
    total_objs = len(objects) + 1
    buf.write(f"xref\n0 {total_objs}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {total_objs} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return buf.getvalue()


def _hex_lockup(company_name: str, sz: str = "36.0") -> str:
    """Render the standard hexagonal Cortea company logo lockup."""
    esc = html.escape
    return (
        '<div class="lockup n-m lk-hex">\n'
        f'<div class="lk-row"><div class="lk-mark"><svg class="mark" width="{sz}" height="{sz}" viewBox="0 0 40 40">'
        '<polygon points="20.00,0.00 37.32,10.00 37.32,30.00 20.00,40.00 2.68,30.00 2.68,10.00" fill="#a8431f"/>'
        '<polygon points="20.00,9.00 29.53,25.50 10.47,25.50" fill="#ffffff"/></svg></div>\n'
        f'<div class="lk-text"><div class="lk-name">{esc(company_name)}</div></div></div>\n'
        "</div>"
    )


def _split_addr_divs(legal_line: str) -> str:
    """Split a ``·``- or newline-delimited legal/address string into ``<div>`` elements."""
    esc = html.escape
    tokens = [t.strip() for t in re.split(r"·|\n", legal_line) if t.strip()]
    return "".join(f"<div>{esc(t)}</div>" for t in tokens)


def _render_kv_tr(k: str, v: str) -> str:
    """Render one ``<tr><th>...</th><td>...</td></tr>`` matching Cortea ``nw`` conventions."""
    esc = html.escape
    if "\n" in v:
        divs = "".join(f"<div>{esc(ln)}</div>" for ln in v.split("\n") if ln)
        return f"<tr><th>{esc(k)}</th><td>{divs}</td></tr>"
    is_prose = "(" in v or ";" in v or "," in v or len(v) > 26
    td_cls = "" if is_prose else ' class="nw"'
    return f"<tr><th>{esc(k)}</th><td{td_cls}><div>{esc(v)}</div></td></tr>"


def _render_lines_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    tbl_cls: str,
) -> str:
    """Render ``<table class="lines {tbl_cls} ">`` without leading line indentation."""
    esc = html.escape
    right_cols = {
        i
        for i, h in enumerate(headers)
        if h.lower() in ("unit price", "amount", "cost", "life (months)", "book quantity", "counted quantity", "variance", "item", "line", "bay")
        and not (i == 0 and h.lower() == "item" and len(headers) > 2)
    }
    main_col = next(
        (i for i, h in enumerate(headers) if h.lower() in ("description", "shown to the approver", "later adjustment", "logged by", "serial", "reference", "name", "address")),
        min(1, max(0, len(headers) - 1)),
    )

    def cell_cls(idx: int) -> str:
        align = "r" if idx in right_cols else "l"
        wrap = "wrap" if (idx == main_col and headers and headers[idx].lower() == "description") else "nw"
        extra = " main" if idx == main_col else ""
        return f"{align} {wrap}{extra}"

    ths = "".join(f'<th class="{cell_cls(i)}">{esc(str(th))}</th>' for i, th in enumerate(headers))
    trs = "\n".join(
        "<tr>" + "".join(f'<td class="{cell_cls(i)}">{esc(str(c))}</td>' for i, c in enumerate(r)) + "</tr>"
        for r in rows
    )
    return f'<table class="lines {tbl_cls} ">\n<thead><tr>{ths}</tr></thead>\n<tbody>\n{trs}\n</tbody>\n</table>'


def _render_totals_table(totals_rows: Sequence[tuple[str, str, bool]]) -> str:
    """Render ``<table class="totals ">``."""
    esc = html.escape
    trs = "".join(
        f'<tr{" class=\"grand\"" if is_grand else ""}><th>{esc(lbl)}</th><td>{esc(val)}</td></tr>'
        for lbl, val, is_grand in totals_rows
    )
    return f'<table class="totals ">{trs}</table>'


def render_html_doc(
    *,
    title: str,
    company_name: str,
    legal_line: str,
    heading: str,
    kv_rows: Sequence[tuple[str, str]] = (),
    table_headers: Sequence[str] = (),
    table_rows: Sequence[Sequence[str]] = (),
    extra_sections: Sequence[tuple[str, Sequence[str], Sequence[Sequence[str]]]] = (),
    messages: Sequence[dict[str, str]] = (),
    paragraphs: Sequence[str] = (),
    body_class: str = "g-erp v-form t-system_export k-company b0",
    doc_family: str = "",
    ref_pair: tuple[str, str] | None = None,
    header_kv: Sequence[tuple[str, str]] = (),
    parties: Sequence[tuple[str, Sequence[str]]] = (),
    totals_rows: Sequence[tuple[str, str, bool]] = (),
    hero_amount: tuple[str, str] | None = None,
    approver_box: tuple[str, str] | None = None,
) -> str:
    """Render a Cortea HTML document matching exact per-family container templates."""
    esc = html.escape

    # Corporate records/ fallback (preserves table.kv / table.lines for records_parser.py)
    if not doc_family:
        fam_css = _FAMILY_CSS["erp_form"]
        head = (
            "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            f"<title>{esc(title)}</title>\n<style>\n{SHARED_TOP_CSS}\n\n\n{fam_css}</style>\n</head>\n"
        )
        b_parts = [
            f'<body class="{esc(body_class)}">',
            '<div class="pfoot"><table class="pfrow"><tr><td class="pf">Synthetic challenge record</td><td class="pn"></td></tr></table></div>',
            f'<div class="rh">{esc(company_name)} - {esc(title)}</div>',
            f'<div class="hd"><span class="co">{esc(company_name)}</span><span class="run"></span></div>',
            f'<div class="legal">{esc(legal_line)}\n</div><h1>{esc(heading)}</h1>',
        ]
        if kv_rows:
            b_parts.append('<table class="kv ">' + "".join(_render_kv_tr(k, v) for k, v in kv_rows) + "</table>")
        for para in paragraphs:
            b_parts.append(f"<p>{esc(para)}</p>")
        if table_headers or table_rows:
            b_parts.append(_render_lines_table(table_headers, table_rows, "tbl-grid"))
        for sec_t, sec_h, sec_r in extra_sections:
            b_parts.append(f'<section class="sec">\n<h3>{esc(sec_t)}</h3>\n{_render_lines_table(sec_h, sec_r, "tbl-grid")}\n</section>')
        b_parts.append("</body>\n</html>\n")
        return head + "\n".join(b_parts)

    css_key = "commercial_classic" if doc_family.startswith("commercial_classic") else doc_family
    fam_css = _FAMILY_CSS.get(css_key, _FAMILY_CSS["erp_form"])

    family_body_classes = {
        "erp_form": "g-erp v-form t-system_export k-company b0",
        "erp_mono": "g-erp v-mono t-acceptance_record k-company b0",
        "hr_form": "g-hr v-form t-personnel_file k-company b0",
        "mail_thread": "g-mail v-web t-email_thread k-company b0",
        "commercial_classic_po": "g-commercial v-classic t-purchase_order k-company b0",
        "commercial_classic_inv": "g-commercial v-classic t-invoice k-company b0",
        "commercial_classic_generic": "g-commercial v-classic t-generic k-company b0",
        "commercial_sidebar_inv": "g-commercial v-sidebar t-invoice k-company b2",
        "contract": "g-contract v-modern t-contract k-company b0",
        "payment_advice": "g-payment v-advice t-payment_confirmation k-company b0",
        "payment_slip": "g-payment v-slip t-payment_confirmation k-bank b0",
        "receipt_slip": "g-receipt v-slip t-expense_receipt k-company b1",
        "registry_cert": "g-registry v-certificate t-registry_extract k-registry serif b0",
    }
    b_cls = family_body_classes.get(doc_family, body_class)
    head_block = (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        f"<title>{esc(title)}</title>\n<style>\n{SHARED_TOP_CSS}\n\n\n{fam_css}</style>\n</head>\n"
        f'<body class="{esc(b_cls)}">\n'
        '<div class="pfoot"><table class="pfrow"><tr><td class="pf">Synthetic challenge record</td><td class="pn"></td></tr></table></div>\n'
    )

    if doc_family == "erp_form":
        ref_k, ref_v = ref_pair if ref_pair else ("Reference", "")
        cells = "".join(
            f'<div class="cell{" widec" if k in ("Supplier", "Customer", "Site") else ""}"><div class="lb">{esc(k)}</div><div class="vl">{esc(v)}</div></div>'
            for k, v in kv_rows
        )
        out = [
            f'<div class="rh">{esc(company_name)} - {esc(title)}</div>',
            f'<div class="hd"><span class="co">{esc(company_name)}</span><span class="run"></span></div>',
            f'<div class="legal">{esc(legal_line)}\n</div><div class="tb"><h1>{esc(heading)}</h1><div class="ref"><div class="lb">{esc(ref_k)}</div><div class="vl">{esc(ref_v)}</div></div></div>',
            f'<div class="fx">{cells}</div>',
            '<div class="body"></div>',
        ]
        if table_headers or table_rows:
            out.append(_render_lines_table(table_headers, table_rows, "tbl-grid"))
            out.append("")
        else:
            out.extend(["", ""])
        if totals_rows:
            out.append(_render_totals_table(totals_rows))
        elif table_headers or table_rows:
            out.append("")
        out.append('<div class="body"></div>')
        if approver_box:
            out.append(f'<div class="appr"><div><div class="lb">{esc(approver_box[0])}</div><div class="vl">{esc(approver_box[1])}</div></div></div>')
            out.extend(["", ""])
        else:
            out.extend(["", "", ""])
        out.append("</body>\n</html>\n")
        return head_block + "\n".join(out)

    if doc_family == "erp_mono":
        kvm = "".join(
            f'<div><span class="k">{esc(k)} <span class="dots">{"." * max(2, 18 - len(k))}</span>:</span><b><div>{esc(v)}</div></b></div>'
            for k, v in kv_rows
        )
        tbl1 = _render_lines_table(table_headers, table_rows, "tbl-none")
        out = [
            f'<div class="rh">{esc(company_name)} - {esc(title)}</div>',
            f'<div class="rn"></div><div class="hd"><span class="co">{esc(company_name)}</span><span></span></div>',
            f'<div>{esc(legal_line)}\n</div><h1>{esc(heading)}</h1>',
            '<div class="eq"></div>',
            "",
            f'<div class="kvm">{kvm}</div>{tbl1}',
            "",
            "",
        ]
        for sec_t, sec_h, sec_r in extra_sections:
            out.append('<section class="sec">')
            out.append(f"<h3>{esc(sec_t)}</h3>")
            out.append(_render_lines_table(sec_h, sec_r, "tbl-none"))
            out.append("</section>")
        out.extend(["", "", "", "</body>\n</html>\n"])
        return head_block + "\n".join(out)

    if doc_family == "mail_thread":
        ref_v = ref_pair[1] if ref_pair else ""
        kv_html = '<table class="kv ">' + "".join(_render_kv_tr(k, v) for k, v in kv_rows) + "</table>"
        out = [
            f'<div class="bar"><b>{esc(company_name)}</b><span>{esc(ref_v)}</span></div>',
            f'<div class="thread" style="border:0;padding:4pt 0 0">{esc(legal_line)}\n</div><h1>{esc(heading)}</h1>',
            kv_html,
        ]
        for msg in messages:
            out.append('<div class="msg">')
            out.append(f'<div class="mh"><span class="f">{esc(msg.get("sender", ""))}</span><span class="d">{esc(msg.get("timestamp", ""))}</span></div>')
            out.append(f'<div class="to">To: {esc(msg.get("to", ""))}</div>')
            out.append(f'<div class="subj">{esc(msg.get("subject", ""))}</div><div class="b"><p class="">{esc(msg.get("body", ""))}</p></div>')
            out.append("</div>")
        out.extend(["", '<div style="margin-top:12pt"></div>', "</body>\n</html>\n"])
        return head_block + "\n".join(out)

    if doc_family == "hr_form":
        ref_k, ref_v = ref_pair if ref_pair else ("Employee number", "")
        kv_html = '<table class="kv ">' + "".join(_render_kv_tr(k, v) for k, v in kv_rows) + "</table>"
        out = [
            f'<div class="rh">{esc(company_name)} · {esc(heading)} · {esc(ref_v)}</div>',
            f'<header class="hd"><div><div class="co">{esc(company_name)}</div><div class="addr small">{esc(legal_line)}\n</div></div><div class="ref"><div>{esc(ref_k)} {esc(ref_v)}</div></div></header>',
            f"<h1>{esc(heading)}</h1>",
            "",
            kv_html,
            "",
            "",
            '<div style="margin-top:14pt">',
            "",
        ]
        for sec_t, sec_h, sec_r in extra_sections:
            out.append('<section class="sec">')
            out.append(f"<h3>{esc(sec_t)}</h3>")
            out.append(_render_lines_table(sec_h, sec_r, "tbl-grid"))
            out.append("</section>")
            out.append("")
        out.extend(["</div>", "</body>\n</html>\n"])
        return head_block + "\n".join(out)

    if doc_family.startswith("commercial_classic"):
        h_kv = '<table class="kv ">' + "".join(_render_kv_tr(k, v) for k, v in header_kv) + "</table>"
        p_blocks = ""
        for p_lbl, p_lines in parties:
            if not p_lines:
                continue
            first_ln = f'<div class="a-name">{esc(p_lines[0])}</div>'
            rest_ln = "".join(f"<div>{esc(x)}</div>" for x in p_lines[1:])
            p_blocks += f'<div><div class="party "><div class="lb">{esc(p_lbl)}</div><div class="addr ">\n{first_ln}{rest_ln}</div>\n</div></div>'
        kv_cls = "wide ruled" if doc_family == "commercial_classic_generic" else ""
        pf_kv = f'<div class="pf-fields"><table class="kv {kv_cls}">' + "".join(_render_kv_tr(k, v) for k, v in kv_rows) + "</table></div>"
        out = [
            '<header class="top">',
            f'  <div class="from">{_hex_lockup(company_name, "36.0")}',
            '<div class="addr small">',
            f"{_split_addr_divs(legal_line)}</div>",
            "</div>",
            f'  <div class="ttl"><h1>{esc(heading)}</h1>{h_kv}</div>',
            "</header>",
            '<div class="parties">',
            f"{p_blocks}{pf_kv}</div>",
            '<div class="intro-wrap"></div>',
            _render_lines_table(table_headers, table_rows, "tbl-filled"),
            "",
            _render_totals_table(totals_rows) if totals_rows else "",
            '<div style="margin-top:16pt">',
            "",
            "",
            "",
            "",
            "</div>",
            "</body>\n</html>\n",
        ]
        return head_block + "\n".join(out)

    if doc_family == "commercial_sidebar_inv":
        h_no = header_kv[0][1] if len(header_kv) > 0 else ""
        h_dt = header_kv[1][1] if len(header_kv) > 1 else ""
        blk_cells = "".join(f'<div class="cell"><div class="lb">{esc(k)}</div><div class="vl">{esc(v)}</div></div>' for k, v in kv_rows)
        p_blocks = ""
        for p_lbl, p_lines in parties:
            if not p_lines:
                continue
            first_ln = f'<div class="a-name">{esc(p_lines[0])}</div>'
            rest_ln = "".join(f"<div>{esc(x)}</div>" for x in p_lines[1:])
            p_blocks += f'<div><div class="party "><div class="lb">{esc(p_lbl)}</div><div class="addr ">\n{first_ln}{rest_ln}</div>\n</div></div>'
        arcs_svg = (
            '<svg class="mark" width="44.0" height="44.0" viewBox="0 0 40 40">'
            '<path d="M 2.5 30 A 17.5 17.5 0 0 1 37.5 30" fill="none" stroke="#7a1f2b" stroke-width="4.2"/>'
            '<path d="M 9 30 A 11 11 0 0 1 31 30" fill="none" stroke="#7a1f2b" stroke-width="4.2"/>'
            '<path d="M 15.5 30 A 4.5 4.5 0 0 1 24.5 30" fill="none" stroke="#b08d57" stroke-width="4.2"/>'
            '<rect x="1" y="34" width="38" height="3.2" fill="#7a1f2b"/></svg>'
        )
        out = [
            '<div class="sb-bg"></div>',
            '<aside class="sb">',
            '  <div class="lockup n-m lk-arcs">',
            f'<div class="lk-row"><div class="lk-mark">{arcs_svg}</div>',
            f'<div class="lk-text"><div class="lk-name">{esc(company_name)}</div></div></div>',
            "</div>",
            "",
            '  <div class="addr ">',
            f"{_split_addr_divs(legal_line)}</div>",
            "",
            f'<div class="blk">{blk_cells}</div></aside>',
            f'<h1>{esc(heading)}</h1><div class="under">No. <b>{esc(h_no)}</b> &nbsp;·&nbsp; Date <b>{esc(h_dt)}</b></div>',
            f'<div class="parties">{p_blocks}</div><div class="intro-wrap"></div>',
            _render_lines_table(table_headers, table_rows, "tbl-filled"),
            "",
            _render_totals_table(totals_rows) if totals_rows else "",
            '<div style="margin-top:16pt">',
            "",
            "",
            "",
            "",
            "",
            "</div>",
            "",
            "</body>\n</html>\n",
        ]
        return head_block + "\n".join(out)

    if doc_family == "contract":
        ref_k, ref_v = ref_pair if ref_pair else ("Party ID", "")
        cols_html = ""
        for _, p_lines in parties:
            if not p_lines:
                continue
            first_ln = f'<div class="a-name">{esc(p_lines[0])}</div>'
            rest_ln = "".join(f"<div>{esc(x)}</div>" for x in p_lines[1:])
            cols_html += f'<div><div class="addr ">\n{first_ln}{rest_ln}</div>\n</div>'
        paras = "".join(f"\n<p>{esc(p)}</p>" for p in paragraphs)
        out = [
            f'<header class="hd">{_hex_lockup(company_name, "28.0")}',
            f'<div class="num">{esc(ref_k)} {esc(ref_v)}</div></header>',
            f'<h1>{esc(heading)}</h1><div class="cols">',
            f"{cols_html}</div>",
            '<div class="body" style="margin-top:16pt">',
            "",
            "",
            _render_lines_table(table_headers, table_rows, "tbl-ruled") + paras,
            "",
            "",
            "",
            "</div>",
            "",
            "",
            "",
            "</body>\n</html>\n",
        ]
        return head_block + "\n".join(out)

    if doc_family == "payment_advice":
        w_no = header_kv[0][1] if len(header_kv) > 0 else ""
        v_dt = header_kv[1][1] if len(header_kv) > 1 else ""
        h_lbl, h_val = hero_amount if hero_amount else ("Amount", "")
        to_name = parties[0][1][0] if (parties and parties[0][1]) else ""
        kv_html = '<table class="kv wide ruled">' + "".join(_render_kv_tr(k, v) for k, v in kv_rows) + "</table>"
        out = [
            f'<header class="top">{_hex_lockup(company_name, "34.0")}',
            '<div class="addr small">',
            f"{_split_addr_divs(legal_line)}</div>",
            "</header>",
            f'<h1>{esc(heading)}</h1><div class="under">Wire reference <b>{esc(w_no)}</b> &nbsp;·&nbsp; Value date <b>{esc(v_dt)}</b></div>',
            '<div class="hero">',
            f'  <div><div class="lb">{esc(h_lbl)}</div><div class="big">{esc(h_val)}</div></div>',
            "</div>",
            '<div class="grid2">',
            '<div><div class="party "><div class="lb">To</div><div class="addr ">',
            f'<div class="a-name">{esc(to_name)}</div></div>',
            f'</div></div>  <div style="flex:1.6">{kv_html}</div>',
            "</div>",
            "",
            "",
            "",
            "</body>\n</html>\n",
        ]
        return head_block + "\n".join(out)

    if doc_family == "payment_slip":
        monogram = "".join(w[0].upper() for w in company_name.split()[:2]) or "BK"
        h_lbl, h_val = hero_amount if hero_amount else ("Amount debited", "")
        kv_html = '<table class="kv ">' + "".join(_render_kv_tr(k, v) for k, v in kv_rows) + "</table>"
        out = [
            '<div class="frame">',
            '<div class="lockup n-m lk-monogram_circle">',
            f'<div class="lk-row"><div class="lk-mark"><svg class="mark" width="28.0" height="28.0" viewBox="0 0 40 40"><circle cx="20" cy="20" r="20" fill="#1f3a5f"/><text x="20" y="26.1" text-anchor="middle" font-family="Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif font-weight="700" font-size="17" fill="#ffffff">{esc(monogram)}</text></svg></div>',
            f'<div class="lk-text"><div class="lk-name">{esc(company_name)}</div></div></div>',
            "</div>",
            "",
            f'<h1>{esc(heading)}</h1><div class="big">{esc(h_val)}</div><div class="biglb">{esc(h_lbl)}</div><div class="cut"></div>',
            kv_html,
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            '<div class="bankaddr"><div class="addr small">',
            "</div>",
            "</div>",
            "</div>",
            "",
            "</body>\n</html>\n",
        ]
        return head_block + "\n".join(out)

    if doc_family == "receipt_slip":
        kv_trs = "".join(f'<tr><td>{esc(k)}</td><td class="a">{esc(v)}</td></tr>' for k, v in kv_rows)
        item_trs = "\n".join(f'<tr><td>{esc(str(r[0]))}</td><td class="a">{esc(str(r[1]))}</td></tr>' for r in table_rows)
        tot_trs = "".join(
            f'<tr class="tot{" grand" if is_grand else ""}"><td>{esc(lbl)}</td><td class="a">{esc(val)}</td></tr>'
            for lbl, val, is_grand in totals_rows
        )
        out = [
            '<div class="c">',
            f'<svg class="mark" width="22.0" height="22.0" viewBox="0 0 40 40"><polygon points="20,2 38,36 2,36" fill="#1d1d1f"/><polygon points="20,17 29.5,36 10.5,36" fill="#ffffff"/></svg><div class="name">{esc(company_name)}</div>',
            f"{_split_addr_divs(legal_line)}</div>",
            '<div class="dash"></div>',
            f'<div class="c ttl">{esc(heading)}</div><table>',
            f"{kv_trs}</table>",
            '<div class="dash"></div>',
            "<table>",
            item_trs,
            "</table>",
            '<div class="dash"></div>',
            f"<table>{tot_trs}</table>",
            "",
            "",
            '<div class="foot">Synthetic challenge record</div>',
            "</body>\n</html>\n",
        ]
        return head_block + "\n".join(out)

    if doc_family == "registry_cert":
        kv_html = '<table class="kv ">' + "".join(_render_kv_tr(k, v) for k, v in kv_rows) + "</table>"
        micro_txt = f"{esc(company_name)} · " * 4
        out = [
            '<div class="frame"></div>',
            '<header class="head">',
            f'  <svg class="mark" width="54.0" height="54.0" viewBox="0 0 40 40">{_REG_SEAL_INNER}</svg>',
            f'  <div class="rname">{esc(company_name)}</div>',
            f'<h1>{esc(heading)}</h1>  <div class="ref">Registration number <b>{esc(legal_line)}</b></div>',
            '  <div class="orn"></div>',
            "</header>",
            "",
            "",
            kv_html,
            "",
            "",
            '<div style="margin-top:12pt"></div>',
        ]
        for sec_t, sec_h, sec_r in extra_sections:
            out.append('<section class="sec">')
            out.append(f"<h3>{esc(sec_t)}</h3>")
            out.append(_render_lines_table(sec_h, sec_r, "tbl-ruled"))
            out.extend(["", "", "", "</section>"])
        out.extend(
            [
                "",
                "",
                "",
                '<div class="cert">',
                f'  <div class="micro">{micro_txt}</div>',
                '  <div class="cert-row">',
                f'    <svg class="mark" width="40.0" height="40.0" viewBox="0 0 40 40">{_REG_SEAL_INNER}</svg>',
                '    <div class="cert-text">',
                f'      <div class="cert-name">{esc(company_name)}</div>',
                f"      <div>Registration number {esc(legal_line)}</div>",
                "    </div>",
                f"    {_REG_GUIL_SVG}",
                "  </div>",
                f'  <div class="micro">{micro_txt}</div>',
                "</div>",
                "",
                "",
                "</body>\n</html>\n",
            ]
        )
        return head_block + "\n".join(out)

    return head_block + "</body>\n</html>\n"


def render_metadata_csv(
    meta_rows: Sequence[tuple[str, str]],
    headers: Sequence[str],
    data_rows: Sequence[Sequence[object]],
    trailing_sections: Sequence[tuple[str, Sequence[str], Sequence[Sequence[object]]]] = (),
    *,
    crlf: bool = False,
) -> str:
    """Render a Cortea metadata-prefixed CSV file (metadata block, blank line, table)."""
    term = "\r\n" if crlf else "\n"
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator=term)
    if meta_rows:
        for k, v in meta_rows:
            writer.writerow([k, v])
        buf.write(term)
    writer.writerow(list(headers))
    for row in data_rows:
        writer.writerow(["" if c is None else str(c) for c in row])
    for sec_title, sec_headers, sec_rows in trailing_sections:
        buf.write(term)
        writer.writerow([sec_title])
        writer.writerow(list(sec_headers))
        for row in sec_rows:
            writer.writerow(["" if c is None else str(c) for c in row])
    return buf.getvalue()
