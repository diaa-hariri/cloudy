<template>
  <div class="min-h-dvh">
    <a href="#main" class="sr-only focus:not-sr-only focus:fixed focus:start-4 focus:top-4 focus:z-50 focus:rounded-md focus:bg-(--ui-bg) focus:px-3 focus:py-2">
      {{ $t('nav.skip') }}
    </a>
    <slot />
    <ShellPalette />
    <ShellHelp />
  </div>
</template>
