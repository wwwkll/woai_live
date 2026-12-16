<script setup lang="ts">
import { computed } from 'vue'
import { displayLabel } from './structuredDoc'

const props = defineProps<{ value: unknown; depth?: number; label?: string }>()
const depth = computed(() => props.depth ?? 0)
const isObject = computed(() => typeof props.value === 'object' && props.value !== null
  && !Array.isArray(props.value))
const isArrayValue = computed(() => Array.isArray(props.value))
const entries = computed(() => isObject.value ? Object.entries(props.value as Record<string, unknown>) : [])
const list = computed(() => isArrayValue.value ? props.value as unknown[] : [])
const complex = (value: unknown) => Array.isArray(value)
  || (typeof value === 'object' && value !== null)
const listHasObjects = computed(() => list.value.some(complex))
</script>

<template>
  <span v-if="value === null || value === undefined" class="sd-null">未提供</span>
  <span v-else-if="typeof value === 'string'" class="sd-text">{{ value.trim() ? value : '（空）' }}</span>
  <span v-else-if="typeof value === 'number' || typeof value === 'boolean'" class="sd-scalar">{{ value }}</span>
  <span v-else-if="isArrayValue && !list.length" class="sd-null">无</span>
  <ul v-else-if="isArrayValue && !listHasObjects" class="sd-list">
    <li v-for="(item, index) in list" :key="index">
      <StructuredValue :value="item" :depth="depth" />
    </li>
  </ul>
  <div v-else-if="isArrayValue" class="sd-array">
    <div v-for="(item, index) in list" :key="index" class="sd-array-item">
      <div class="sd-array-title">{{ label || '条目' }} {{ index + 1 }}</div>
      <StructuredValue :value="item" :depth="depth + 1" />
    </div>
  </div>
  <div v-else-if="isObject" class="sd-object">
    <template v-for="[key, item] in entries" :key="key">
      <details v-if="complex(item)" class="sd-detail" open>
        <summary>{{ displayLabel(key) }}</summary>
        <div class="sd-detail-body">
          <StructuredValue :value="item" :depth="depth + 1" />
        </div>
      </details>
      <div v-else class="sd-field">
        <div class="sd-label">{{ displayLabel(key) }}</div>
        <div class="sd-value"><StructuredValue :value="item" :depth="depth + 1" /></div>
      </div>
    </template>
  </div>
</template>
