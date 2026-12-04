import type { DepartmentOption } from './api/index.ts'

export type DepartmentBranch<T> = T & {
  children?: DepartmentBranch<T>[]
  parentContinues: boolean[]
  lastSibling: boolean
}

export function buildDepartmentTree<T extends DepartmentOption>(
  departments: readonly T[]
): DepartmentBranch<T>[] {
  const ids = new Set(departments.map((department) => department.id))
  const branches = new Map<string | null, T[]>()
  for (const department of departments) {
    const parent =
      department.parent_id && ids.has(department.parent_id) ? department.parent_id : null
    const siblings = branches.get(parent)
    if (siblings) siblings.push(department)
    else branches.set(parent, [department])
  }

  function branch(parent: string | null, parentContinues: boolean[]): DepartmentBranch<T>[] {
    const siblings = branches.get(parent) ?? []
    return siblings.map((department, index) => {
      const lastSibling = index === siblings.length - 1
      const children = branch(department.id, [...parentContinues, !lastSibling])
      return {
        ...department,
        parentContinues,
        lastSibling,
        ...(children.length ? { children } : {})
      }
    })
  }

  return branch(null, [])
}
