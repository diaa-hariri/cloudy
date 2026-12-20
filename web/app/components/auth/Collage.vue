<script setup lang="ts">
// Decorative panel beside the sign-in form on wide screens: generated landscapes (tests/native/auth_tiles.py), no
// photographs. Each tile loads only when the panel is shown (min-width 1024 px); narrower screens get a 1-pixel
// placeholder, so phones and the iPhone app's sign-in sheet download nothing.
const tiles = Array.from({ length: 16 }, (_, i) => `/brand/signin/tile-${String(i + 1).padStart(2, '0')}.webp`)
const blank = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='
</script>

<template>
  <div class="relative isolate overflow-hidden bg-[#0b0d1c]" aria-hidden="true">
    <div class="absolute -inset-x-[12%] -inset-y-[10%] grid -rotate-6 grid-cols-4 gap-4">
      <picture v-for="(tile, i) in tiles" :key="tile" class="block" :class="i % 4 === 1 || i % 4 === 3 ? 'translate-y-[12%]' : ''">
        <source media="(min-width: 1024px)" :srcset="tile">
        <img :src="blank" alt="" width="480" height="480" loading="lazy" decoding="async" class="aspect-square size-full rounded-3xl object-cover opacity-90">
      </picture>
    </div>
    <div class="absolute inset-0 bg-linear-to-t from-[#0b0d1c]/95 via-[#0b0d1c]/25 to-[#0b0d1c]/10" />
    <p class="font-title absolute inset-x-14 bottom-16 text-6xl leading-none font-semibold text-white xl:text-7xl">
      {{ $t('auth.welcome') }}
    </p>
  </div>
</template>
