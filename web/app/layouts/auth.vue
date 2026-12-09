<template>
  <div class="min-h-dvh flex flex-col items-center justify-center px-4 py-10">
    <NuxtLink to="/" class="mb-8 flex items-center gap-3 rounded-md focus-visible:outline-2 focus-visible:outline-(--ui-primary)">
      <img src="/brand/cloudy.svg" alt="" width="40" height="40" class="rounded-[10px]">
      <span class="text-xl font-semibold text-(--ui-text-highlighted)">{{ $t('brand.name') }}</span>
    </NuxtLink>
    <main id="main" class="w-full max-w-sm rounded-xl bg-(--ui-bg) p-6 sm:p-8 shadow-(--cloudy-shadow-sheet) ring-1 ring-(--ui-border)">
      <slot />
    </main>
    <LanguageSwitch class="mt-6" />
  </div>
</template>
