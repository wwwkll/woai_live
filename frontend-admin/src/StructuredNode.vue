<script setup lang="ts">
import { computed } from 'vue'
import type { DocNode } from './structuredDoc'
import StructuredValue from './StructuredValue.vue'

const props = defineProps<{ node: DocNode; isOpen: (id: string) => boolean }>()
const emit = defineEmits<{ (e: 'toggle', id: string): void }>()
const open = computed(() => props.isOpen(props.node.id))
const levelClass = computed(() => `sd-level-${Math.min(props.node.level, 4)}`)
</script>

<template>
  <section class="sd-node" :class="levelClass" :data-sd="node.id">
    <button type="button" class="sd-node-head" :aria-expanded="open" @click="emit('toggle', node.id)">
      <span class="sd-chev" :class="{ open }">▶</span>
      <span class="sd-node-title">{{ node.title }}</span>
      <span v-if="node.subtitle" class="sd-node-sub">{{ node.subtitle }}</span>
      <span v-if="node.badge" class="sd-badge">{{ node.badge }}</span>
    </button>
    <div v-show="open" class="sd-node-body">
      <div v-for="(group, index) in node.groups" :key="index" class="sd-group">
        <div v-if="group.title" class="sd-group-title">{{ group.title }}</div>
        <div v-for="field in group.fields" :key="field.key" class="sd-field">
          <div class="sd-label">{{ field.label }}</div>
          <div class="sd-value"><StructuredValue :value="field.value" /></div>
        </div>
      </div>
      <div v-if="node.table" class="sd-table-wrap">
        <table class="sd-table">
          <thead>
            <tr><th v-for="column in node.table.columns" :key="column.key">{{ column.label }}</th></tr>
          </thead>
          <tbody>
            <tr v-for="(row, index) in node.table.rows" :key="index">
              <td v-for="column in node.table.columns" :key="column.key">
                <StructuredValue :value="row[column.key]" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <StructuredNode v-for="child in node.children" :key="child.id" :node="child" :is-open="isOpen"
                      @toggle="emit('toggle', $event)" />
    </div>
  </section>
</template>
