<script setup lang="ts">
// The design's animated Lens logo (06-animations), small, for a gallery section whose items are still on
// their way: it draws only after 0.4 s (CSS delay), so a section that loads sooner never shows it, and it
// plays once. Reduced motion shows its final state. The gradient id is unique per instance.
const id = useId()
</script>

<template>
  <span class="cloudy-mark" role="status" :aria-label="$t('common.loading')">
    <svg viewBox="0 0 100 100" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient :id="`${id}-t4`" x1="1" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFF7E9" /><stop offset="0.5" stop-color="#FFF0F4" /><stop offset="1" stop-color="#ECEBFF" /></linearGradient>
      </defs>
      <g class="s-tile"><path d="M50 0C88 0 100 12 100 50S88 100 50 100 0 88 0 50 12 0 50 0Z" :fill="`url(#${id}-t4)`" /><path d="M50 0.4C87.7 0.4 99.6 12.3 99.6 50S87.7 99.6 50 99.6 0.4 87.7 0.4 50 12.3 0.4 50 0.4Z" fill="none" stroke="rgba(14,16,36,0.08)" stroke-width="0.8" /></g>
      <g transform="translate(1 -1)">
        <g fill="none" stroke-width="9">
          <path class="s-sg" pathLength="100" d="M67.04 49.78A19.5 19.5 0 0 1 62.38 67.17" stroke="#F59E1B" style="--sg: 0s" />
          <path class="s-sg" pathLength="100" d="M61.17 68.38A19.5 19.5 0 0 1 43.78 73.04" stroke="#FF5A3C" style="--sg: 0.05s" />
          <path class="s-sg" pathLength="100" d="M42.14 72.60A19.5 19.5 0 0 1 29.40 59.86" stroke="#E83E8C" style="--sg: 0.1s" />
          <path class="s-sg" pathLength="100" d="M28.96 58.22A19.5 19.5 0 0 1 33.62 40.83" stroke="#7A5CFF" style="--sg: 0.15s" />
          <path class="s-sg" pathLength="100" d="M34.83 39.62A19.5 19.5 0 0 1 52.22 34.96" stroke="#2F9BFF" style="--sg: 0.2s" />
        </g>
        <circle class="k s-pu" cx="48" cy="54" r="7" fill="#0E1024" />
      </g>
      <circle class="k s-glow" cx="75" cy="25" r="5.5" fill="none" stroke="#FF5A3C" stroke-width="1.2" />
      <circle class="k s-dot" cx="75" cy="25" r="5.5" fill="#FF5A3C" />
    </svg>
  </span>
</template>
