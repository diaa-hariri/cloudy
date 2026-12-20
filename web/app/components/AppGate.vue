<script setup lang="ts">
import type { AppId } from '~/utils/types'

// Basket, Agenda and Tempo (D-190): the page only when the account may use the app and it is on; otherwise
// the reason (turned off, no access, not installed). Access changes apply in place (cloudy_apps_changed).
const props = defineProps<{ app: AppId }>()
const { session } = useSession()
const allowed = computed(() => session.value?.apps[props.app] === true && session.value?.app_states?.[props.app] !== false)
</script>

<template>
  <div :data-app="app" class="contents">
    <slot v-if="allowed" />
    <main v-else-if="session" id="main" class="px-4 py-10"><AppUnavailable :app="app" /></main>
  </div>
</template>
