<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { color, graphic, init, use } from 'echarts/core'
import type { ComposeOption, EChartsType, SelectChangedEvent } from 'echarts/core'
import { PieChart } from 'echarts/charts'
import type { PieSeriesOption } from 'echarts/charts'
import { TooltipComponent } from 'echarts/components'
import type { TooltipComponentOption } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([PieChart, TooltipComponent, CanvasRenderer])

const props = defineProps<{
  total: number
  slices: { id: string; label: string; tokens: number; percent: string; color: string }[]
}>()
const target = ref<HTMLElement | null>(null)
const selectedId = ref<string | null>(null)
const selected = computed(() => props.slices.find((slice) => slice.id === selectedId.value))
let chart: EChartsType | undefined
let observer: ResizeObserver | undefined

function render(): void {
  selectedId.value = selected.value?.id ?? null
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  const option: ComposeOption<PieSeriesOption | TooltipComponentOption> = {
    animation: !reducedMotion,
    animationDuration: 420,
    animationDurationUpdate: 200,
    tooltip: {
      trigger: 'item',
      triggerOn: 'mousemove',
      renderMode: 'richText',
      confine: true,
      backgroundColor: '#242733',
      borderWidth: 0,
      padding: [8, 12],
      textStyle: { color: '#fff', fontSize: 12 },
      formatter: (params) => {
        const slice = Array.isArray(params) ? undefined : props.slices[params.dataIndex]
        return slice
          ? `${slice.label}\n${slice.tokens.toLocaleString()} Token · ${slice.percent}`
          : ''
      }
    },
    series: [
      {
        type: 'pie',
        radius: ['64%', '85%'],
        padAngle: 0,
        selectedMode: 'single',
        selectedOffset: 7,
        label: { show: false },
        labelLine: { show: false },
        itemStyle: {
          borderRadius: 6,
          borderColor: '#fbfcff',
          borderWidth: props.slices.length > 1 ? 2 : 0
        },
        emphasis: {
          scaleSize: 4,
          focus: 'self',
          itemStyle: { shadowBlur: 12, shadowColor: 'rgba(68,53,140,0.18)' }
        },
        blur: { itemStyle: { opacity: 0.57 } },
        data: props.slices.map((slice) => ({
          id: slice.id,
          name: slice.id,
          value: slice.tokens,
          selected: slice.id === selectedId.value,
          itemStyle: {
            color: new graphic.LinearGradient(0, 0, 1, 1, [
              { offset: 0, color: color.lift(slice.color, 0.18) },
              { offset: 1, color: slice.color }
            ])
          }
        }))
      }
    ]
  }
  chart?.setOption(option, true)
}

function toggleSlice(index: number): void {
  chart?.dispatchAction({ type: 'toggleSelect', seriesIndex: 0, dataIndex: index })
}

onMounted(() => {
  if (!target.value) return
  chart = init(target.value, undefined, { renderer: 'canvas' })
  chart.on('selectchanged', (event) => {
    const index = (event as SelectChangedEvent).selected[0]?.dataIndex[0]
    selectedId.value = index === undefined ? null : (props.slices[index]?.id ?? null)
  })
  render()
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(target.value)
})
watch(() => props.slices, render)
onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.dispose()
})
</script>

<template>
  <div class="department-chart">
    <div class="department-ring">
      <div ref="target" class="department-ring-plot" aria-hidden="true" />
      <div class="department-ring-total" aria-live="polite" aria-atomic="true">
        <span>总 Token</span>
        <strong>{{ total.toLocaleString() }}</strong>
      </div>
    </div>
    <ul class="department-legend" aria-label="成员占比分布">
      <li v-for="(slice, index) in slices" :key="slice.id">
        <button
          class="legend-button"
          type="button"
          :aria-pressed="selectedId === slice.id"
          :style="{ '--slice-color': slice.color }"
          @click="toggleSlice(index)"
        >
          <span class="legend-dot" aria-hidden="true" />
          <span class="legend-name">
            {{ slice.label }}
            <small v-if="selectedId === slice.id" class="legend-tokens">
              {{ slice.tokens.toLocaleString() }} Token
            </small>
          </span>
          <strong>{{ slice.percent }}</strong>
        </button>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.department-chart {
  display: grid;
  grid-template-columns: auto minmax(0, 280px);
  justify-content: center;
  align-items: center;
  gap: 12px clamp(20px, 4vw, 48px);
  padding: 10px 16px;
  border: 1px solid var(--gray-150);
  border-radius: 12px;
  background: radial-gradient(ellipse at 34% 48%, var(--main-50), transparent 56%), var(--gray-25);
}
.department-ring {
  position: relative;
  display: grid;
  place-items: center;
  width: clamp(188px, 23vw, 244px);
  aspect-ratio: 1;
}
.department-ring-plot {
  position: absolute;
  inset: 0;
}
.department-ring-total {
  position: relative;
  display: grid;
  align-content: center;
  justify-items: center;
  gap: 2px;
  width: 50%;
  text-align: center;
  pointer-events: none;
}
.department-ring-total strong,
.department-legend strong {
  color: var(--color-text);
  font-variant-numeric: tabular-nums;
}
.department-ring-total strong {
  font-size: clamp(20px, 2.1vw, 29px);
  line-height: 1.2;
  overflow-wrap: anywhere;
}
.department-ring-total span {
  font-size: 12px;
  color: var(--color-text-secondary);
}
.department-legend {
  display: grid;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.legend-button {
  display: grid;
  grid-template-columns: 10px minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 38px;
  padding: 6px 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--color-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.legend-button:hover {
  background: var(--bg-container);
}
.legend-button[aria-pressed='true'] {
  border-color: color-mix(in srgb, var(--slice-color), white 65%);
  background: color-mix(in srgb, var(--slice-color), white 92%);
}
.legend-button:focus-visible {
  outline: 2px solid var(--main-700);
  outline-offset: 1px;
}
.legend-dot {
  height: 10px;
  border-radius: 50%;
  background: var(--slice-color);
}
.legend-name {
  overflow-wrap: anywhere;
}
.legend-tokens {
  display: block;
  color: var(--color-text-secondary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
@media (max-width: 560px) {
  .department-chart {
    grid-template-columns: minmax(0, 1fr);
    justify-items: center;
    padding-bottom: 16px;
  }
  .department-legend {
    width: min(100%, 260px);
  }
}
</style>
