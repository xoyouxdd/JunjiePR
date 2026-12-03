import { api, json } from './api.js';
import { formModal } from './dialogs.js';
import { esc, fmt, today } from './format.js';
import { toast } from './toast.js';

function deductionDateAction(row) {
  const control = row.effective_date_correction;
  if (!control) return '';
  const label = control.mode === 'admin' ? '代为更正扣分日期' : '更正扣分日期';
  return `<button type="button" class="secondary" data-correct-deduction-date="${Number(row.id)}" ${control.locked ? 'disabled' : ''}>${label}</button>${control.locked ? '<span class="badge warn">已月结 · 不可更正</span>' : ''}`;
}

function dateInput(value, min, max, label) {
  return `<label>${label}<input type="date" name="effective_on" value="${esc(value)}" min="${esc(min)}" max="${esc(max)}" required></label>`;
}

function score(points) { return `${points ? '−' : ''}${fmt(points)} 分`; }

function datePreview(form, { load, render, unchanged }) {
  const input = form.elements.effective_on;
  const feedback = form.querySelector('[data-date-preview]');
  const submit = form.querySelector('[type=submit]');
  let current, controller;
  const refresh = async () => {
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    current = null;
    submit.disabled = true;
    feedback.classList.remove('error');
    if (!input.value || !input.validity.valid || input.value === unchanged) {
      feedback.textContent = input.value === unchanged ? '请选择与当前生效日不同的日期。' : '请选择有效的扣分生效日。';
      return;
    }
    feedback.textContent = '正在核对计分月份…';
    try {
      const preview = await load(input.value, signal);
      if (signal.aborted || !form.isConnected) return;
      current = preview;
      render(feedback, preview);
      submit.disabled = false;
    } catch (error) {
      if (signal.aborted || !form.isConnected) return;
      feedback.textContent = error.message;
      feedback.classList.add('error');
    }
  };
  input.addEventListener('input', refresh);
  refresh();
  return {
    refresh,
    get() {
      if (!current || current.effective_on !== input.value) throw new Error('请先核对所选日期的计分预览');
      return current;
    },
  };
}

const previewRegion = '<div class="field-hint" data-date-preview role="status" aria-live="polite"></div>';

async function confirmDeductionEntryDate(data, levelCode, levelLabel, materialMessage, previousDate) {
  const incident = data.get('occurred_on');
  const initialValue = previousDate || (levelCode === 'STATEMENT' ? incident : today());
  const query = new URLSearchParams();
  for (const field of ['employee_id', 'deduction_type_id', 'deduction_level_id', 'occurred_on']) query.set(field, data.get(field));
  let selection, preview;
  const accepted = await formModal('确认提交扣分', `${esc(levelLabel)}<br>原事件日期 ${esc(incident)}`,
    `${dateInput(initialValue, incident, today(), '扣分生效日')}${previewRegion}<p class="field-hint">${esc(materialMessage)}</p>`, '确认提交', {
      onReady: form => {
        preview = datePreview(form, {
          load: (effective, signal) => {
            query.set('effective_on', effective);
            return api('/api/deductions/effective-date-preview?' + query, { signal });
          },
          render: (region, plan) => {
            region.textContent = `本条计分月份 ${plan.month} · ${score(plan.points)}${plan.loa_excluded ? '（LOA 当月不计分）' : ''}`;
          },
        });
      },
      onSubmit: () => { selection = preview.get(); },
    });
  return accepted ? selection : null;
}

function scorePreview(region, plan) {
  const { old_month: from, new_month: to, old_points: oldPoints, new_points: newPoints } = plan;
  const rows = from === to ? [[from, oldPoints, newPoints]] : [[from, oldPoints, 0], [to, 0, newPoints]];
  region.innerHTML = `<strong>本条记录的月度扣分</strong><table class="declaration-date-impact"><thead><tr><th scope="col">计分月份</th><th scope="col">更正前</th><th scope="col">更正后</th></tr></thead><tbody>${rows.map(([month, before, after]) => `<tr><td>${esc(month)}</td><td>${esc(score(before))}</td><td>${esc(score(after))}</td></tr>`).join('')}</tbody></table>`;
}

async function openDeductionDateCorrection(recordId, isCurrent) {
  const url = `/api/deductions/${recordId}/effective-date`;
  try {
    const record = await api(url);
    if (!isCurrent()) return null;
    const history = record.history?.length ? `<details><summary>查看更正记录</summary><ul>${record.history.map(item => `<li>${esc(item.old_date)} → ${esc(item.new_date)} · ${esc(item.operator)} · ${esc(item.reason)}</li>`).join('')}</ul></details>` : '';
    const subtitle = `${esc(record.employee_name)} · ${esc(record.employee_no)} · ${esc(record.level_name)}<br>原事件日期 ${esc(record.incident_on)} · 登记日期 ${esc(record.submitted_at.slice(0, 10))}<br>当前生效日 ${esc(record.current_effective_on)} · 计分月份 ${esc(record.old_month)}`;
    let preview, saved;
    const completed = await formModal(record.mode === 'admin' ? '代为更正扣分日期' : '更正扣分日期', subtitle,
      `${dateInput(record.current_effective_on, record.incident_on, record.today, '更正后的生效日')}${previewRegion}<label>更正原因<textarea name="reason" maxlength="500" required></textarea></label><p class="field-hint">原事件日期、登记时间和材料保留。更正原因和操作人会留档。</p>${history}`, '确认更正', {
        lockWhileSubmitting: true,
        onReady: form => {
          preview = datePreview(form, {
            unchanged: record.current_effective_on,
            load: async (effective, signal) => {
              const latest = await api(`${url}?${new URLSearchParams({ effective_on: effective })}`, { signal });
              if (latest.revision !== record.revision) {
                throw new Error(`记录已变化，最新生效日为 ${latest.current_effective_on}。请关闭弹窗后重新打开核对。`);
              }
              return latest;
            },
            render: scorePreview,
          });
        },
        onSubmit: async form => {
          if (!isCurrent()) throw new Error('页面已切换，请返回登记记录后重试');
          const plan = preview.get();
          const reason = form.elements.reason.value.trim();
          if (!reason) throw new Error('请填写更正原因');
          saved = (await api(url, json('PATCH', { effective_on: plan.effective_on, confirmation: plan.confirmation, reason }))).record;
        },
      });
    if (completed) toast(`扣分日期已更正，计入 ${saved.deduction_month}`);
    return completed ? saved : null;
  } catch (error) {
    if (error.name !== 'AbortError') toast(error.message, true);
    return null;
  }
}

export { confirmDeductionEntryDate, deductionDateAction, openDeductionDateCorrection };
