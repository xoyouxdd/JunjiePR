import { api, json } from './api.js';
import { registerPageCleanup, unregisterPageCleanup } from './context.js';
import { bindDialogLayer, formModal } from './dialogs.js';
import { esc } from './format.js';
import { toast } from './toast.js';

const path = '/api/hr/employee-account-changes';
const review = payload => api(path + '/review', json('POST', payload));

function personLabel(person) {
  return [person.name, person.employee_no, person.attraction, person.employee_type || 'Type未填写', person.account_status].join(' · ');
}

function recordList(rows) {
  return rows.length
    ? `<ul>${rows.map(row => `<li>${esc(row.label)} ${esc(row.count)} 条</li>`).join('')}</ul>`
    : '<p>未查到业务关联</p>';
}

function identityDialog(body, initial, isCurrent) {
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    overlay.innerHTML = `<section class="modal-card form-modal" role="dialog" aria-modal="true" aria-labelledby="hrIdentityTitle">
      <h3 id="hrIdentityTitle"></h3><form class="form-stack" novalidate></form></section>`;
    document.body.appendChild(overlay);
    const title = overlay.querySelector('h3');
    const form = overlay.querySelector('form');
    let step = 1;
    let busy = false;
    let details;
    let draft = { employee_id: '', old_employee_no: '', employee_type: /^intern$/i.test(body.employee_type.trim()) ? '' : body.employee_type,
      account_enabled: '', reason: '' };
    const candidates = initial.candidates.filter(item => /^intern$/i.test(item.employee_type));

    const render = () => {
      const headings = ['核对同名员工', '核对实习档案', '确认实习转正'];
      title.textContent = headings[step - 1];
      form.dataset.step = step;
      if (step === 1) {
        form.innerHTML = `<p>发现同名员工。请对照 HR 转正记录，确认是否为同一员工。</p>
          <ul>${initial.candidates.map(item => `<li>${esc(personLabel(item))}</li>`).join('')}</ul>
          ${initial.can_create ? '' : '<p>所填工号已占用。请核对转正，或返回修改工号。</p>'}
          <div class="modal-actions"><button type="button" class="secondary" data-choice="cancel">取消</button>
          ${initial.can_create ? '<button type="button" class="secondary" data-choice="different">确认是不同人员</button>' : ''}
          ${candidates.length ? '<button type="submit" class="primary">核对转正</button>' : ''}</div>`;
      } else if (step === 2) {
        form.innerHTML = `<label>实习档案<select name="employee_id" required><option value="">请选择实习档案</option>
          ${candidates.map(item => `<option value="${item.id}">${esc(personLabel(item))}</option>`).join('')}</select></label>
          <label>原员工号<input name="old_employee_no" inputmode="numeric" maxlength="8" required value="${esc(draft.old_employee_no)}"></label>
          <label>正式员工Type<input name="employee_type" maxlength="80" required value="${esc(draft.employee_type)}" placeholder="如 Comp28、Comp40"></label>
          <label>转正后登录账号<select name="account_enabled" required><option value="">请选择</option><option value="true">启用</option><option value="false">停用</option></select></label>
          <label>转正依据<textarea name="reason" maxlength="300" required placeholder="填写已核对的 HR 转正记录或单据编号">${esc(draft.reason)}</textarea></label>
          <p>正式工号 ${esc(body.employee_no)}。将沿用原档案的角色、景点圈和密码设置。</p>
          <p class="modal-field-error" data-error role="alert"></p>
          <div class="modal-actions"><button type="button" class="secondary" data-choice="back">上一步</button>
          <button type="button" class="secondary" data-choice="cancel">取消</button><button type="submit" class="primary">查看转正预览</button></div>`;
        form.elements.employee_id.value = draft.employee_id;
        form.elements.account_enabled.value = draft.account_enabled;
      } else {
        const blocked = details.blockers.length > 0;
        form.innerHTML = `<p>${esc(personLabel(details.source))}</p>
          <p>正式工号 <strong>${esc(details.official_no)}</strong> · ${esc(details.employee_type)} · ${details.account_enabled ? '启用' : '停用'}</p>
          <p>原员工档案和业务记录继续沿用。实习结束日期将清除，已有登录会话将退出。</p>
          ${details.duplicate ? `<p>正式工号档案 ${esc(personLabel(details.duplicate))}</p>
            <div><strong>实习档案关联</strong>${recordList(details.source_records)}</div>
            <div><strong>正式档案关联</strong>${recordList(details.duplicate_records)}</div>
            ${details.overlaps.map(item => `<p><strong>${esc(item.label)}</strong> ${esc(item.values.join('、'))}</p>`).join('')}
            ${blocked ? '' : '<p>系统将撤销误建档案的登录并释放正式工号。误建档案和纠错过程留档，可从操作记录撤销。</p>'}` : ''}
          ${blocked ? `<div role="status"><strong>需要人工复核</strong><ul>${details.blockers.map(item => `<li>${esc(item)}</li>`).join('')}</ul></div>` : ''}
          <p class="modal-field-error" data-error role="alert"></p>
          <div class="modal-actions"><button type="button" class="secondary" data-choice="back">上一步</button>
          <button type="button" class="secondary" data-choice="cancel">取消</button>
          ${blocked ? '' : '<button type="submit" class="primary">确认转正</button>'}</div>`;
      }
      form.querySelector('select,[data-choice="back"],[data-choice="cancel"]')?.focus();
    };

    const conversionBody = () => ({ ...body, ...draft, account_enabled: draft.account_enabled === 'true' });
    const capture = () => { draft = Object.fromEntries(new FormData(form)); };
    const closeOnNavigation = () => layer.close(null);
    const layer = bindDialogLayer(overlay, { allowClose: () => !busy, onClose: value => {
      unregisterPageCleanup(closeOnNavigation);
      resolve(value);
    } });
    registerPageCleanup(closeOnNavigation);
    render();
    form.onclick = event => {
      const choice = event.target.closest('[data-choice]')?.dataset.choice;
      if (!choice || busy) return;
      if (choice === 'back') {
        if (step === 2) capture();
        step--;
        render();
      } else {
        layer.close(choice === 'different' ? { action: 'create' } : null);
      }
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (busy || !isCurrent()) return;
      if (step === 1) {
        if (candidates.length) { step = 2; render(); }
        return;
      }
      const submit = form.querySelector('[type=submit]');
      if (!submit || !form.reportValidity()) return;
      if (step === 2) capture();
      busy = true;
      form.querySelectorAll('button,input,select,textarea').forEach(node => { node.disabled = true; });
      try {
        if (step === 2) {
          details = await review(conversionBody());
          if (!isCurrent()) return;
          step = 3;
          render();
        } else {
          const saved = await api(path, json('POST', { ...conversionBody(), expected_digest: details.digest }));
          busy = false;
          layer.close({ action: 'converted', saved });
        }
      } catch (error) {
        form.querySelector('[data-error]').textContent = error.message;
      } finally {
        busy = false;
        form.querySelectorAll('button,input,select,textarea').forEach(node => { node.disabled = false; });
        if (!isCurrent()) layer.close(null);
      }
    };
  });
}

async function reviewNewEmployee(payload, isCurrent) {
  // The conversion flow uses identity and Type only. A new-account password is never sent in a preview.
  const { employee_no, name, attraction_id, employee_type } = payload;
  const body = { employee_no, name, attraction_id, employee_type };
  const initial = await review(body);
  if (!isCurrent()) return null;
  const choice = initial.candidates.length ? await identityDialog(body, initial, isCurrent) : { action: 'create' };
  return choice && { ...choice, digest: initial.digest };
}

function employeeAccountChangesPanel() {
  return `<details class="panel account-status-panel hr-tool-panel" id="hrAccountChanges"><summary><span><strong>开户与转正操作记录</strong>
    <small>查看操作结果并撤销仍可安全回退的操作</small></span><span class="badge">展开</span></summary>
    <div class="account-status-content" data-account-changes></div></details>`;
}

function bindEmployeeAccountChanges(page) {
  const panel = document.getElementById('hrAccountChanges');
  const content = panel.querySelector('[data-account-changes]');
  let loading = false;
  const load = async (beforeId = null) => {
    if (!panel.open || loading) return;
    loading = true;
    content.textContent = '正在读取操作记录…';
    try {
      const data = await api(beforeId ? `${path}?before_id=${beforeId}` : path);
      if (!page.isCurrent()) return;
      content.innerHTML = data.items.length ? data.items.map(row => `<div class="form-stack">
        <strong>${esc(row.name)} · ${row.kind === 'creation' ? '开户' : '转正'}</strong>
        <span>${row.old_no && row.old_no !== row.new_no ? `${esc(row.old_no)} → ` : ''}${esc(row.new_no)} · ${esc(row.created_at.replace('T', ' '))}
          ${row.corrected_duplicate ? ' · 纠正误建档案' : ''}${row.undone ? ' · 已撤销' : ''}</span>
        ${row.undone ? '' : `<div class="actions"><button class="secondary" type="button" data-undo-change="${row.id}">撤销操作</button></div>`}</div>`).join('')
        : '<p>暂无开户与转正操作记录。</p>';
      if (beforeId || data.next_before_id) {
        content.insertAdjacentHTML('beforeend', `<div class="actions">
          ${beforeId ? '<button type="button" class="secondary" data-newest-changes>返回最新记录</button>' : ''}
          ${data.next_before_id ? '<button type="button" class="secondary" data-older-changes>查看更早记录</button>' : ''}</div>`);
        content.querySelector('[data-newest-changes]')?.addEventListener('click', () => load());
        content.querySelector('[data-older-changes]')?.addEventListener('click', () => load(data.next_before_id));
      }
      content.querySelectorAll('[data-undo-change]').forEach(button => {
        button.onclick = async () => {
          const row = data.items.find(item => String(item.id) === button.dataset.undoChange);
          const undone = await formModal('撤销员工账号操作', `${esc(row.name)} · ${esc(row.new_no)}`,
            '<p>系统将检查后续变更，并撤销本次开户或恢复转正前的档案设置。当前登录会话将退出。</p>' +
            '<label>撤销原因<textarea name="reason" maxlength="300" required></textarea></label>', '确认撤销', {
              lockWhileSubmitting: true,
              onSubmit: async form => {
                if (!page.isCurrent()) throw new Error('请返回员工管理后重新操作');
                const reason = form.elements.reason.value.trim();
                if (!reason) throw new Error('请填写撤销原因');
                await api(`${path}/${row.id}/undo`, json('POST', { reason }));
              },
            });
          if (undone) {
            toast('已撤销员工账号操作');
            page.reload();
          }
        };
      });
    } catch (error) {
      if (page.isCurrent()) content.textContent = error.message;
    } finally {
      loading = false;
    }
  };
  panel.addEventListener('toggle', () => load());
}

export { bindEmployeeAccountChanges, employeeAccountChangesPanel, reviewNewEmployee };
