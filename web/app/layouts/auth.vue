<script setup lang="ts">
// Sign-in, recovery, invitation and app-consent pages: the form column (wordmark, theme, page, server line,
// language) and, on wide screens, the decorative photo panel. In right-to-left languages the columns mirror.
const { discovery, load } = useDiscovery()
const host = ref('')
onMounted(() => {
  host.value = window.location.host
  load()
})
</script>

<template>
  <div class="min-h-dvh bg-(--ui-bg-muted) lg:grid lg:grid-cols-[minmax(26rem,35rem)_1fr] dark:bg-(--ui-text-inverted)">
    <div class="flex min-h-dvh flex-col px-6 py-6 sm:px-12 lg:py-10 xl:px-[4.5rem]">
      <header class="flex items-center justify-between gap-4">
        <NuxtLink to="/" class="rounded-md focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-(--ui-primary)">
          <img src="/brand/word-cloudy.svg" :alt="$t('brand.name')" width="118" height="32" class="h-8 w-auto dark:hidden">
          <img src="/brand/word-cloudy-dark.svg" :alt="$t('brand.name')" width="118" height="32" class="hidden h-8 w-auto dark:block">
        </NuxtLink>
        <AuthThemeToggle />
      </header>
      <main id="main" class="mx-auto flex w-full max-w-[26rem] flex-1 flex-col justify-center py-10 lg:mx-0">
        <slot />
      </main>
      <footer class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-xs text-(--ui-text-dimmed)">
        <span v-if="host" class="hidden lg:inline" dir="auto">{{ $t('auth.server', { host }) }}<template v-if="discovery?.version"> · {{ $t('brand.name') }} {{ discovery.version }}</template></span>
        <LanguageSwitch class="-ms-2.5" />
      </footer>
    </div>
    <AuthCollage class="hidden lg:block" />
  </div>
</template>
