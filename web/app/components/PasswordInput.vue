<script setup lang="ts">
// Password field with a show/hide control: an eye icon, or with `text`, a "Show"/"Hide" word (sign-in page design).
// The accessible name always says what it acts on.
withDefaults(defineProps<{ autocomplete: string; text?: boolean; ui?: Record<string, string> }>(), { text: false, ui: () => ({}) })
const model = defineModel<string>({ required: true })
const visible = ref(false)
</script>

<template>
  <UInput v-model="model" :type="visible ? 'text' : 'password'" :autocomplete="autocomplete" required class="w-full" size="lg" :ui="{ trailing: 'pe-1.5', ...ui }">
    <template #trailing>
      <UButton
        v-if="text"
        color="neutral"
        variant="soft"
        size="sm"
        class="rounded-lg px-3"
        :aria-label="visible ? $t('common.hidePassword') : $t('common.showPassword')"
        :aria-pressed="visible"
        @click="visible = !visible"
      >{{ visible ? $t('common.hide') : $t('common.show') }}</UButton>
      <UButton
        v-else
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
