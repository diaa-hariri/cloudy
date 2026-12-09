<template>
  <div class="flex min-h-dvh flex-col">
    <a href="#main" class="sr-only focus:not-sr-only focus:absolute focus:start-4 focus:top-4 focus:z-50 focus:rounded-md focus:bg-(--ui-bg) focus:px-3 focus:py-2">{{ $t('nav.skip') }}</a>
    <header class="border-b border-(--ui-border) bg-(--ui-bg)">
      <div class="flex h-16 items-center gap-3 px-4 sm:px-6">
        <img src="/brand/cloudy.svg" alt="" width="32" height="32" class="rounded-[8px]">
        <span class="me-auto text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('brand.name') }}</span>
        <LanguageSwitch />
      </div>
    </header>
    <main id="main" class="w-full flex-1 px-4 py-6 sm:px-6"><slot /></main>
  </div>
</template>
