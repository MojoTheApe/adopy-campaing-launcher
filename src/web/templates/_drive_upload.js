// Included inside Campaign Builder. Share the picker's single in-flight read.
var driveTag = '', driveActive = false, driveFolders = [], driveDelay = 7000;
function driveOffline() {
  if (!driveActive) return;
  driveDelay = Math.min(60000, driveDelay * 2);
  driveTag = '';
  document.body.dataset.drive = 'offline';
  driveFolders = [];
  document.querySelectorAll('.drive-dialog select').forEach(s=>s.replaceChildren());
}
function driveCatalog(data, tag) {
  if (data.source !== 'drive' && !driveActive) return;
  driveActive = true;
  if (data.error || data.source !== 'drive') {
    driveOffline();
    data.files = [];
    data.source = 'drive';
    return;
  }
  driveDelay = 7000;
  driveTag = tag || '';
  driveFolders = data.folders || [];
  document.body.dataset.drive = data.can_upload ? 'upload' : 'read';
}
(function(){

  function refresh(full) {
    if (!driveActive || document.hidden || !document.body.classList.contains('cbd-open')) return;
    if (full) driveTag = '';
    window.cbRefreshCreatives(0).then(cbCreativesRedraw);
  }
  function poll() {
    refresh(false);
    setTimeout(poll, driveDelay);
  }
  setTimeout(poll, driveDelay);
  document.addEventListener('visibilitychange', function(){ refresh(true); });
  window.addEventListener('online', function(){ refresh(true); });
  document.addEventListener('click', function(e){
    if (!(e.target instanceof Element) || !e.target.closest('.drive-open') || document.body.dataset.drive !== 'upload') return;
    var box = document.createElement('dialog');
    box.className = 'drive-dialog';
    box.setAttribute('aria-label', 'Upload creative');
    box.innerHTML = '<strong>Upload creative to Drive</strong>' +
      '<label>Find folder<input type="search"></label><label>Destination<select></select></label>' +
      '<label>Creative<input type="file" accept=".jpg,.jpeg,.png,.webp,.gif,.mp4,.mov,.webm"></label>' +
      '<label>Filename<input type="text" maxlength="180"></label>' +
      '<progress max="1" value="0"></progress><div role="status"></div>' +
      '<footer><button type="button">Close</button><button type="button">Upload</button></footer>';
    document.body.append(box);
    var [filter, file, name] = box.querySelectorAll('input');
    var dest = box.querySelector('select'), status = box.querySelector('[role=status]');
    var [cancel, submit] = box.querySelectorAll('button'), progress = box.querySelector('progress');
    var controller, intent, last, confirm;
    function folders(){
      dest.replaceChildren();
      driveFolders.forEach(function(item){
        var label = item.folder || 'Shared library';
        if (label.toLowerCase().includes(filter.value.toLowerCase())) dest.add(new Option(label, item.selection));
      });
    }
    folders();
    filter.oninput = folders;
    file.onchange = function(){ name.value = file.files[0]?.name || ''; last = null; };
    function close(){
      if (controller) {
        controller.abort();
        if (!confirm) fetch('/api/drive-upload', {method:'POST', headers:{
          'X-Drive-Intent':intent, 'X-Drive-Offset':'0', 'X-Drive-Cancel':'1'
        }}).catch(function(){});
      } else { box.close(); box.remove(); }
    }
    cancel.onclick = close;
    box.oncancel = function(event){ event.preventDefault(); close(); };
    submit.onclick = async function(){
      var asset = file.files[0];
      if (!asset || !asset.size || !dest.value || !name.value || asset.size > 2147483648) {
        status.textContent = 'Choose a folder, filename and file up to 2 GiB.';
        return;
      }
      var key = JSON.stringify([name.value, dest.value]);
      if (key !== last) {
        last = key;
        var data = JSON.stringify({id:Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,'0')).join(''), name:name.value,
                                   size:asset.size, folder:dest.value});
        intent = Array.from(new TextEncoder().encode(data), b=>b.toString(16).padStart(2,'0')).join('');
      }
      var controls = [file, name, filter, dest, submit];
      controls.forEach(c=>c.disabled=true);
      controller = new AbortController();
      cancel.textContent = 'Cancel';
      progress.value = 0;
      var message = '', watchdog, timedOut = false;
      try {
        for (var offset = 0; offset < asset.size; offset += 1048576) {
          var end = Math.min(asset.size, offset + 1048576);
          confirm = end === asset.size;
          status.textContent = confirm ? 'Waiting for Drive confirmation…' : 'Uploading…';
          watchdog = setTimeout(()=>{ timedOut = true; controller.abort(); }, 180000);
          var response = await fetch('/api/drive-upload', {method:'POST',
            body:asset.slice(offset, end), signal:controller.signal,
            headers:{'X-Drive-Intent':intent, 'X-Drive-Offset':String(offset)}});
          var result = await response.json();
          clearTimeout(watchdog);
          if (!response.ok || result.state !== (confirm ? 'confirmed' : 'pending')) {
            message = result.error;
            throw new Error();
          }
          progress.value = end / asset.size;
        }
        status.textContent = 'Uploaded. Search for the new file in the picker.';
        driveTag = '';
        Promise.resolve(_cbCreativesInflight).then(()=>window.cbRefreshCreatives(0)).then(cbCreativesRedraw);
        controls = [];
      } catch (_) {
        status.textContent = message || (!timedOut && controller.signal.aborted && !confirm ?
          'Cancelled. Retry to start over.' : 'Upload not confirmed. Retry to check and finish.');
        submit.textContent = 'Retry';
      } finally {
        clearTimeout(watchdog);
        controls.forEach(c=>c.disabled=false);
        cancel.textContent = 'Close';
        controller = null;
      }
    };
    box.showModal();
  });
})();
