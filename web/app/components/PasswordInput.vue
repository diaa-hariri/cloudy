<script setup lang="ts">
defineProps<{ autocomplete: string }>()
const model = defineModel<string>({ required: true })
const visible = ref(false)
</script>

<template>
  <UInput v-model="model" :type="visible ? 'text' : 'password'" :autocomplete="autocomplete" required class="w-full" size="lg" :ui="{ trailing: 'pe-1' }">
    <template #trailing>
      <UButton
        color="neutral"
        variant="link"
        size="sm"
        :icon="visible ? 'i-lucide-eye-off' : 'i-lucide-eye'"
        :aria-label="visible ? $t('common.hidePassword') : $t('common.showPassword')"
        :aria-pressed="visible"
        @click="visible = !visible"
      />
    </template>
  </UInput>
</template>
