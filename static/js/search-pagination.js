(function () {
  const results = Array.from(document.querySelectorAll('.osi-results .osi-result'));
  const navigation = document.querySelector('.osi-search-pagination');
  const pageSize = 20;
  if (!navigation || results.length <= pageSize) return;

  const previous = navigation.querySelector('[data-page="previous"]');
  const next = navigation.querySelector('[data-page="next"]');
  const status = navigation.querySelector('[data-page-status]');
  const pages = Math.ceil(results.length / pageSize);
  let page = 0;

  function showPage() {
    results.forEach((result, index) => {
      result.hidden = index < page * pageSize || index >= (page + 1) * pageSize;
    });
    previous.disabled = page === 0;
    next.disabled = page === pages - 1;
    status.textContent = `Page ${page + 1} of ${pages}`;
  }

  function changePage(offset) {
    page += offset;
    showPage();
    document.querySelector('.osi-results').scrollIntoView({block: 'start'});
  }

  previous.addEventListener('click', () => changePage(-1));
  next.addEventListener('click', () => changePage(1));
  navigation.hidden = false;
  showPage();
})();
