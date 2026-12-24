<script>
  let { compact = false } = $props()
</script>
<svg class:compact class="hero-art" viewBox="0 0 480 310" aria-hidden="true">
  <defs>
    <linearGradient id="crest" x1="0" y1="0" x2="1" y2="1">
      <stop style="stop-color:var(--accent,#a8f3ff)" stop-opacity=".72"/><stop offset=".52" style="stop-color:var(--accent-deep,#37a4ff)" stop-opacity=".26"/><stop offset="1" style="stop-color:var(--accent,#73e8ff)" stop-opacity=".06"/>
    </linearGradient>
    <radialGradient id="nebula" cx=".6" cy=".45" r=".5">
      <stop style="stop-color:var(--accent-deep,#119adb)" stop-opacity=".39"/><stop offset="1" style="stop-color:var(--accent-deep,#119adb)" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="ribbon" x1="0" y1="0" x2="1" y2="1"><stop style="stop-color:var(--glass-deep-art,#082536)"/><stop offset=".56" style="stop-color:var(--glass-hero-art,#294f74)"/><stop offset="1" style="stop-color:var(--bg,#0a1829)"/></linearGradient>
  </defs>
  <g class="art-bloom"><ellipse cx="264" cy="145" rx="201" ry="130" fill="url(#nebula)"/></g>
  <g class="art-orbits" fill="none" stroke="url(#crest)">
    <ellipse cx="257" cy="162" rx="166" ry="101" transform="rotate(-17 257 162)" opacity=".43"/>
    <ellipse cx="257" cy="162" rx="190" ry="115" transform="rotate(-17 257 162)" opacity=".36"/>
    <ellipse cx="257" cy="162" rx="214" ry="130" transform="rotate(-17 257 162)" opacity=".28"/>
    <ellipse cx="257" cy="162" rx="237" ry="145" transform="rotate(-17 257 162)" opacity=".18"/>
    <path d="M222 45v25m-12-13h25M385 141v15m-8-7h15M144 220v12m-6-6h12" opacity=".7"/>
    <circle style="fill:var(--accent,#95e8ff)" cx="137" cy="118" r="3"/><circle style="fill:var(--accent,#95e8ff)" cx="361" cy="212" r="2"/><circle style="fill:var(--accent,#95e8ff)" cx="305" cy="53" r="2"/>
  </g>
  <g class="art-crest" fill="url(#ribbon)" stroke="url(#crest)" stroke-width="1">
    <path d="m156 108 44-14 66 95 51-74 50-17-103 150-108-140z"/>
    <path d="m156 108 44-14 66 95-10 22z" style="fill:var(--accent-deep,#49c4ff)" fill-opacity=".14"/>
    <path d="m266 189 51-74 50-17-103 150-8-37z" style="fill:var(--accent,#bddcff)" fill-opacity=".07"/>
    <path d="m341 86 40-13-17 24-40 12z" style="fill:var(--accent,#73e8ff)" fill-opacity=".22"/>
    <path d="m264 249 43-22-30 42-13 5-9-14z" style="fill:var(--accent-deep,#32bce7)" fill-opacity=".2"/>
  </g>
</svg>
