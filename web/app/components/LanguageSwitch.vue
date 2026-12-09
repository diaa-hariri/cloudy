<script setup lang="ts">
// Language for this browser; signed-in users set their account language in Account settings.
const { locale, locales, setLocale } = useI18n()
const items = computed(() => locales.value.map((l) => ({ label: l.name ?? l.code, value: l.code })))
const current = computed({
  get: () => locale.value,
  set: (code: string) => setLocale(code as 'en' | 'fr' | 'ar'),
})
</script>

<template>
  <USelect v-model="current" :items="items" icon="i-lucide-languages" variant="ghost" size="sm" class="w-40" :aria-label="$t('account.language')" />
</template>
