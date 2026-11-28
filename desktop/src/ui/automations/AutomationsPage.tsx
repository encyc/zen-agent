/** The automations page: a titled shell for now — Task 3 fills the task
 * grid, filters, the keep-awake banner and the templates. */

import { useT } from '../../i18n/locale'
import css from './AutomationsPage.module.css'

export function AutomationsPage() {
  const t = useT()
  return (
    <div className={css.page} data-automations-page>
      <h1 className={css.title}>{t('panel.automations.title')}</h1>
    </div>
  )
}
