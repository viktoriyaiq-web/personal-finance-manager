document.addEventListener('DOMContentLoaded', function () {
  const typeSelect = document.getElementById('operation-type');
  if (!typeSelect) return;
  const categoryField = document.getElementById('category-field');
  const targetField = document.getElementById('target-field');
  const categorySelect = document.getElementById('category-select');
  function updateFields() {
    const kind = typeSelect.value;
    categoryField.classList.toggle('hidden', kind === 'transfer');
    targetField.classList.toggle('hidden', kind !== 'transfer');
    Array.from(categorySelect.options).forEach(function (option) {
      option.hidden = kind === 'transfer' || option.dataset.type !== kind;
    });
    const firstVisible = Array.from(categorySelect.options).find(function (option) { return !option.hidden; });
    if (firstVisible) categorySelect.value = firstVisible.value;
  }
  typeSelect.addEventListener('change', updateFields);
  updateFields();
});
