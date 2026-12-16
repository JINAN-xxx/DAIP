import { decodeVoid, http } from '../../../shared/http.ts'
import { boolean, list, number, object, string } from '../../../shared/validation.ts'
import type { WorkStep } from './index.ts'

export interface ScheduleConfig {
  title: string
  goal: string
  model_id: string
  skill_slugs: string[]
  time: string
  weekday: number | null
}

export interface ScheduleDraft {
  id: string
  configuration: ScheduleConfig
}

export interface WorkSchedule {
  id: string
  configuration: ScheduleConfig
  version: number
  nextRunAt: string | null
  waitingForCapacity: boolean
}

export interface ScheduleRun {
  id: string
  taskId: string | null
  scheduledFor: string | null
  createdAt: string
  status: string
  error: string | null
}

const nullableString = (value: unknown) => (value == null ? null : string(value))
function parseConfiguration(value: unknown): ScheduleConfig {
  const config = object(value)
  return {
    title: string(config.title),
    goal: string(config.goal),
    model_id: string(config.model_id),
    skill_slugs: list(string)(config.skill_slugs),
    time: string(config.time),
    weekday: config.weekday == null ? null : number(config.weekday)
  }
}
function parseSchedule(value: unknown): WorkSchedule {
  const row = object(value)
  return {
    id: string(row.id),
    configuration: parseConfiguration(row.configuration),
    version: number(row.version),
    nextRunAt: nullableString(row.next_run_at),
    waitingForCapacity: boolean(row.waiting_for_capacity)
  }
}

export function scheduleDraftFromStep(step: WorkStep): ScheduleDraft | null {
  if (
    step.name !== 'draft_work_schedule' ||
    step.status !== 'succeeded' ||
    step.result?.success !== true
  )
    return null
  try {
    return {
      id: step.id,
      configuration: parseConfiguration(object(step.result.data).schedule_draft)
    }
  } catch {
    return null
  }
}

function parseRun(value: unknown): ScheduleRun {
  const row = object(value)
  return {
    id: string(row.id),
    taskId: nullableString(row.task_id),
    scheduledFor: nullableString(row.scheduled_for),
    createdAt: string(row.created_at),
    status: string(row.status),
    error: nullableString(row.error)
  }
}

const path = '/work/schedules'
const schedulePath = (id: string) => path + '/' + encodeURIComponent(id)

export const listSchedules = (signal: AbortSignal) =>
  http.request(path, { signal, decode: list(parseSchedule) })

export const createSchedule = (config: ScheduleConfig, requestId: string, signal: AbortSignal) =>
  http.request(path, {
    method: 'POST',
    signal,
    body: { ...config, client_request_id: requestId },
    decode: parseSchedule
  })

export const updateSchedule = (
  schedule: WorkSchedule,
  config: ScheduleConfig,
  enabled: boolean,
  signal: AbortSignal
) =>
  http.request(schedulePath(schedule.id), {
    method: 'PATCH',
    signal,
    body: { ...config, expected_version: schedule.version, enabled },
    decode: parseSchedule
  })

export const deleteSchedule = (schedule: WorkSchedule, signal: AbortSignal) =>
  http.request(schedulePath(schedule.id) + '?expected_version=' + schedule.version, {
    method: 'DELETE',
    signal,
    decode: decodeVoid
  })

export const listScheduleRuns = (id: string, offset: number, signal: AbortSignal) =>
  http.request(schedulePath(id) + '/runs?offset=' + offset, { signal, decode: list(parseRun) })

export const runSchedule = (id: string, requestId: string, signal: AbortSignal) =>
  http.request(schedulePath(id) + '/runs', {
    method: 'POST',
    signal,
    body: { client_request_id: requestId },
    decode: parseRun
  })
