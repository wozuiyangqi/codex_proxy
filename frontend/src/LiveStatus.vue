<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, computed } from 'vue'
import type { Message } from './types'
import { liveLabel } from './presentation.js'
const props = defineProps<{ message: Message }>()
const clock = ref(Date.now())
const elapsed = computed(() => Math.max(0, Math.floor((clock.value - props.message.created) / 1000)))
let timer: number
onMounted(() => {
  timer = window.setInterval(() => (clock.value = Date.now()), 1000)
})
onBeforeUnmount(() => window.clearInterval(timer))
</script>
<template>
  <div class="thinking">
    <i></i><i></i><i></i>{{ liveLabel(message, elapsed) }} <span> · 已用 {{ elapsed }} 秒</span>
  </div>
</template>
<style scoped>
span {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  font-size: 12px;
}
</style>
