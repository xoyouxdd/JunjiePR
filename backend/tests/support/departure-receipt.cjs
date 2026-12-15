'use strict';
const assert = require('node:assert/strict');

async function verifyDepartureReceipt(page, response) {
  assert(response.ok(), await response.text());
  const {executed, result} = await response.json();
  assert.equal(executed, true);
  assert(result.line && result.post);
  const dialog = page.getByRole('dialog', {name:'已确认上岗', exact:true});
  await dialog.locator('[data-departure-receipt]').waitFor();
  assert((await dialog.innerText()).includes(result.post));
  await dialog.getByRole('button', {name:'关闭', exact:true}).click();
  await dialog.waitFor({state:'detached'});
  await page.locator('#rotationPersonalTasks, [data-formal-rotation-todo]').getByText('已手动确认，请出发', {exact:true}).waitFor();
}
module.exports = {verifyDepartureReceipt};
