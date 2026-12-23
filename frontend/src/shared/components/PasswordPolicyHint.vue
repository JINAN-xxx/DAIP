<script setup lang="ts">
import { computed } from 'vue'
import { CheckCircleOutlined, MinusCircleOutlined } from '@ant-design/icons-vue'
import { passwordRules } from '../passwordPolicy.ts'

const props = withDefaults(defineProps<{ password: string; username?: string }>(), { username: '' })
const rules = computed(() => passwordRules(props.password, props.username))
const accepted = computed(() => rules.value.every((rule) => rule.met))
</script>

<template>
  <div class="password-policy" aria-label="密码强度要求">
    <div class="password-policy__heading">
      <span>密码强度要求</span>
      <span v-if="password" aria-live="polite" :class="{ 'password-policy__met': accepted }">
        {{ accepted ? '符合强密码策略' : '尚未满足全部要求' }}
      </span>
    </div>
    <ul>
      <li v-for="rule in rules" :key="rule.label" :class="{ 'password-policy__met': rule.met }">
        <CheckCircleOutlined v-if="rule.met" aria-label="已满足" />
        <MinusCircleOutlined v-else aria-label="未满足" />
        <span>{{ rule.label }}</span>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.password-policy {
  margin-top: 8px;
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
.password-policy__heading {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 12px;
  font-weight: 500;
}
.password-policy ul {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px 8px;
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
}
.password-policy li {
  display: flex;
  align-items: flex-start;
  gap: 5px;
}
.password-policy li:last-child {
  grid-column: 1 / -1;
}
.password-policy li :deep(svg) {
  margin-top: 2px;
}
.password-policy__met {
  color: #22824b;
}
@media (max-width: 560px) {
  .password-policy ul {
    grid-template-columns: 1fr;
  }
}
</style>
