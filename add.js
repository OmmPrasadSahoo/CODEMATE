document.getElementById('googleLogin').addEventListener('click', async () => {
  const r = await fetch('/login');
  const data = await r.json();
  if (data.auth_url) window.location = data.auth_url;
});

document.getElementById('listDocsBtn').addEventListener('click', async () => {
  const r = await fetch('/list_docs');
  if (r.status === 401) return alert('Please sign in with Google first (click Sign in).');
  const data = await r.json();
  const list = document.getElementById('docsList');
  list.innerHTML = '';
  data.docs.forEach(d => {
    const el = document.createElement('div');
    el.innerHTML = `<label><input type="checkbox" value="${d.id}"> ${d.name}</label>`;
    list.appendChild(el);
  });
  document.getElementById('docsPanel').style.display = 'block';
});

document.getElementById('importDocsBtn').addEventListener('click', async () => {
  const checked = Array.from(document.querySelectorAll('#docsList input[type=checkbox]:checked')).map(i => i.value);
  if (!checked.length) return alert('Select docs first');
  const res = await fetch('/import_docs', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({doc_ids: checked})});
  const j = await res.json();
  if (j.imported) alert('Imported: ' + j.imported.map(i => i.title).join(', '));
});
