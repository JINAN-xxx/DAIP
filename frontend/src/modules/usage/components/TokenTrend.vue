<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use } from 'echarts/core'
import type { EChartsType } from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { DailyTokenUsage } from '../api/index.ts'

use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])
const props = defineProps<{ points: DailyTokenUsage[] }>()
const target = ref<HTMLElement | null>(null)
const axisFormat = new Intl.NumberFormat('zh-CN', { notation: 'compact' })
let chart: EChartsType | undefined
let observer: ResizeObserver | undefined

function render(): void {
  chart?.setOption({
    animation: false,
    color: ['#6155ee', '#b1a5fa'],
    grid: { left: 52, right: 18, top: 12, bottom: 30 },
    tooltip: {
      trigger: 'axis',
      confine: true,
      renderMode: 'richText',
      axisPointer: { type: 'shadow' },
      valueFormatter: (value: unknown) => `${Number(value).toLocaleString()} Token`
    },
    xAxis: {
      type: 'category',
      data: props.points.map(({ day }) => day.slice(5).replace('-', '/')),
      axisTick: { show: false },
      axisLine: { lineStyle: { color: '#e1e4ed' } },
      axisLabel: { color: '#606779', hideOverlap: true }
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitNumber: 4,
      axisLabel: { color: '#606779', formatter: (value: number) => axisFormat.format(value) },
      splitLine: { lineStyle: { color: '#eceef3' } }
    },
    series: [
      {
        name: '输入 Token',
        type: 'bar',
        stack: 'tokens',
        barMaxWidth: 30,
        data: props.points.map((point) => point.input_tokens)
      },
      {
        name: '输出 Token',
        type: 'bar',
        stack: 'tokens',
        barMaxWidth: 30,
        data: props.points.map((point) => point.output_tokens)
      }
    ]
  })
}

onMounted(() => {
  if (!target.value) return
  chart = init(target.value, undefined, { renderer: 'canvas' })
  render()
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(target.value)
})
watch(() => props.points, render)
onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.dispose()
})
</script>

<template>
  <div
    ref="target"
    class="token-trend"
    role="img"
    :aria-label="
      '每日 Token 用量，' +
      points
        .map((point) => `${point.day} 输入 ${point.input_tokens}，输出 ${point.output_tokens}`)
        .join('。')
    "
  />
</template>

<style scoped>
.token-trend {
  width: 100%;
  height: 220px;
  min-width: 0;
}
@media (max-width: 680px) {
  .token-trend {
    height: 190px;
  }
}
</style>
