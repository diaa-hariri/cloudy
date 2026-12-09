<script setup lang="ts">
definePageMeta({ layout: 'auth', guest: true })
const { t } = useI18n()
useHead({ title: () => t('links.activate.title') })
</script>

<template>
  <AuthLinkFlow kind="activate" check-path="auth/activation/check" complete-path="auth/activation/complete" />
</template>
