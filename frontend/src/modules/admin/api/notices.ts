import { http } from '../../../shared/http.ts'
import { list, number, object, string } from '../../../shared/validation.ts'

export interface PublishedNotice {
  id: string
  version: number
  title: string
  content: string
  application?: { module: 'agents' | 'skills'; view: 'review' | 'mine' }
}

export function listPublishedNotices(signal: AbortSignal): Promise<PublishedNotice[]> {
  return http.request('/admin/notices/published?include_approvals=true', {
    signal,
    decode: (value) => {
      const page = object(value)
      const notices = list((item): PublishedNotice => {
        const notice = object(item)
        return {
          id: string(notice.id),
          version: notice.version === undefined ? 1 : number(notice.version),
          title: string(notice.title),
          content: string(notice.content)
        }
      })(page.items)
      const approvals = list((item): PublishedNotice => {
        const notice = object(item)
        if (
          (notice.module !== 'agents' && notice.module !== 'skills') ||
          (notice.view !== 'review' && notice.view !== 'mine')
        )
          throw new Error('上架通知类型无效')
        return {
          id: string(notice.id),
          version: 1,
          title: string(notice.title),
          content: string(notice.content),
          application: { module: notice.module, view: notice.view }
        }
      })(page.approvals ?? [])
      return [...approvals, ...notices]
    }
  })
}
