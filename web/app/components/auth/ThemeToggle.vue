<script setup lang="ts">
// Light or dark for this browser before signing in (signed-in users choose it in the account menu).
const colorMode = useColorMode()
const dark = computed(() => colorMode.value === 'dark')
</script>

<template>
  <UButton
    color="neutral"
    variant="ghost"
    size="md"
    square
    :icon="dark ? 'i-lucide-sun' : 'i-lucide-moon'"
    :aria-label="dark ? $t('auth.lightTheme') : $t('auth.darkTheme')"
    @click="colorMode.preference = dark ? 'light' : 'dark'"
  />
</template>
