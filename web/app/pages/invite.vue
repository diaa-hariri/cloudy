<script setup lang="ts">
definePageMeta({ layout: 'auth', guest: true })
const { t } = useI18n()
useHead({ title: () => t('links.invite.title') })
</script>

<template>
  <AuthLinkFlow kind="invite" check-path="auth/invitations/check" complete-path="auth/invitations/accept" ask-name />
</template>
