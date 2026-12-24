<svg class="svg-defs" height="0" width="0" aria-hidden="true" focusable="false">
  <defs>
    <!-- An original map: neutral in the center, with directional RGB deviation only around edges. -->
    <filter id="vexora-refraction" x="-10%" y="-10%" width="120%" height="120%" color-interpolation-filters="sRGB">
      <feImage href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='480' height='160' viewBox='0 0 480 160'%3E%3Cdefs%3E%3ClinearGradient id='x'%3E%3Cstop stop-color='%23008080'/%3E%3Cstop offset='.15' stop-color='%23808080'/%3E%3Cstop offset='.85' stop-color='%23808080'/%3E%3Cstop offset='1' stop-color='%23ff8080'/%3E%3C/linearGradient%3E%3ClinearGradient id='y' x1='0' y1='0' x2='0' y2='1'%3E%3Cstop stop-color='%23800080' stop-opacity='.7'/%3E%3Cstop offset='.2' stop-color='%23808080' stop-opacity='0'/%3E%3Cstop offset='.8' stop-color='%23808080' stop-opacity='0'/%3E%3Cstop offset='1' stop-color='%2380ff80' stop-opacity='.7'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='480' height='160' fill='url(%23x)'/%3E%3Crect width='480' height='160' fill='url(%23y)'/%3E%3C/svg%3E" x="0%" y="0%" width="100%" height="100%" preserveAspectRatio="none" result="map"/>
      <feDisplacementMap in="SourceGraphic" in2="map" scale="16" xChannelSelector="R" yChannelSelector="G"/>
    </filter>
  </defs>
</svg>
