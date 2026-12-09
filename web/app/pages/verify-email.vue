<script setup lang="ts">
definePageMeta({ layout: 'auth', guest: true })
const { t } = useI18n()
useHead({ title: () => t('links.verify.title') })
</script>

<template>
  <AuthLinkFlow kind="verify" check-path="auth/register/check" complete-path="auth/register/complete" />
</template>
