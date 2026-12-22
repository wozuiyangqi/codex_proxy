<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{ index: number }>()
const shades = [
  ['#e7e7ff', '#8d8bed', '#433a83'],
  ['#dcf4ea', '#67c6ae', '#155b51'],
  ['#ffead9', '#ffa267', '#873f26'],
  ['#fbe2ec', '#eb84af', '#923866'],
  ['#e1efff', '#79b6ff', '#29599e'],
  ['#fff2c4', '#f5c13c', '#825616'],
  ['#ecf2d3', '#a6c357', '#526624'],
  ['#e9edf0', '#94a7ba', '#354459'],
]
const c = computed(() => shades[props.index] || shades[7])
</script>
<template>
  <svg class="bot" viewBox="0 0 48 48" aria-hidden="true" fill="none">
    <rect width="48" height="48" rx="16" :fill="c[0]" />
    <g :stroke="c[2]" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
      <g :fill="c[1]">
        <path v-if="index === 1" d="M18 18C7 17 10 5 10 5s9 2 11 11m9 2C41 17 38 5 38 5s-9 2-11 11" />
        <path v-else-if="index === 2" d="M23 18Q8 10 15 5q6-3 9 10Q28 1 34 6q6 6-9 12" />
        <path v-else-if="index === 5" d="M14 18 11 7l8 5 5-9 5 9 8-5-3 11Z" />
        <path v-else-if="index === 3 || index === 6" d="M12 19 10 7l11 8h6L38 7l-2 12" />
        <g v-else>
          <path d="M24 16V9" />
          <circle cx="24" cy="7.5" r="3.3" />
        </g>
        <rect x="5" y="23" width="38" height="9.5" rx="3.5" />
        <rect x="8" y="14" width="32" height="25" rx="11" />
      </g>
      <rect x="11.5" y="19" width="25" height="16" rx="7.5" fill="#fffdf7" />
      <g :stroke="c[2]" stroke-width="2.9">
        <path v-if="index === 2 || index === 6" d="m16 27 2-2 2 2m8 0 2-2 2 2" />
        <path v-else d="M18 25.5v2.4m12-2.4v2.4" />
      </g>
      <path v-if="index !== 0" d="M22 30q2 2 4 0" />
      <path v-else d="M22 30h4" />
    </g>
    <path d="M14 30h2m16 0h2" stroke="#f3aa8e" stroke-width="1.8" stroke-linecap="round" />
  </svg>
</template>
