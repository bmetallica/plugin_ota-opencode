// Der Reiter „Dokumente“: Hochladen mit Rückfrage, Ändern an Ort und Stelle,
// Freigabe in einem Fenster. `aktion`, `melden`, `oeffnen` kommen aus ansicht.js.
"use strict";

const KANTE = "(?:^|[\\s_\\-(\\[])", ENDE = "(?=$|[\\s_\\-)\\]])";
const VERSION_IM_NAMEN = [
  new RegExp(KANTE + "(?:version|vers|ver|v|release|rev|r)[\\s._-]*(\\d+(?:[._]\\d+){0,3}(?:-?(?:rc|beta|alpha)\\d*)?)" + ENDE, "i"),
  new RegExp(KANTE + "(20\\d\\d[-_.](?:0[1-9]|1[0-2])(?:[-_.][0-3]\\d)?)" + ENDE),
  new RegExp(KANTE + "(\\d+(?:\\.\\d+){1,3})" + ENDE),
];

// „Handbuch_v2.2.pdf“ → Name „Handbuch“, Version „2.2“.
function deute(datei) {
  const stamm = datei.replace(/\.[A-Za-z0-9]{1,6}$/, "");
  for (const [i, muster] of VERSION_IM_NAMEN.entries()) {
    const m = stamm.match(muster);
    if (!m) continue;
    const name = stamm.replace(m[0], " ").replace(/[\s_]+/g, " ").replace(/^[\s\-]+|[\s\-]+$/g, "");
    if (name) return { name, version: m[1].replace(/_/g, i === 1 ? "-" : ".") };
  }
  return { name: stamm.replace(/_/g, " "), version: "" };
}
const schluessel = (name) => deute(name).name.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");

// Ein Vorschlag für die nächste Version: 2.1 → 2.2.
function naechste(bezeichnung) {
  const m = bezeichnung.match(/^(v?(?:\d+\.)*)(\d+)$/i);
  return m ? m[1] + (Number(m[2]) + 1) : "";
}

document.addEventListener("DOMContentLoaded", () => {
  const $ = (s, in_ = document) => in_.querySelector(s);
  const $$ = (s, in_ = document) => [...in_.querySelectorAll(s)];

  // --- Menüs und Fenster -------------------------------------------------
  document.addEventListener("click", (ev) => {
    $$("details.menue[open]").forEach((m) => { if (!m.contains(ev.target) || ev.target.closest("button, a")) m.open = false; });
  });
  document.addEventListener("keydown", (ev) => {
    const m = ev.key === "Escape" && $("details.menue[open]");
    if (m) { m.open = false; $("summary", m).focus(); }
  });
  $$("[data-zu]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));
  $$("[data-dialog]").forEach((b) => b.addEventListener("click", () => {
    const d = document.getElementById(b.dataset.dialog);
    $$("input[type=hidden]", d).forEach((i) => { i.value = b.dataset[i.name] || ""; });
    const m = $(".meldung", d);
    if (m) m.hidden = true;
    d.showModal();
  }));
  if (new URLSearchParams(location.search).has("freigabe")) $("#freigabe")?.showModal();

  const filter = $("#filter");
  filter?.addEventListener("input", () => {
    const worte = filter.value.toLowerCase().split(/\s+/).filter(Boolean);
    let n = 0;
    $$(".dokliste > li").forEach((li) => {
      li.hidden = !worte.every((w) => li.dataset.suche.toLowerCase().includes(w));
      if (!li.hidden) n++;
    });
    $("#filter-leer").hidden = n > 0;
  });

  // --- Ändern an Ort und Stelle -------------------------------------------
  $$(".feld").forEach((knopf) => knopf.addEventListener("click", () => {
    const feld = knopf.dataset.feld;
    const halter = knopf.closest("[data-was]");
    const alt = halter.dataset[feld] || "";
    const ein = document.createElement("input");
    ein.className = "feld-eingabe";
    ein.value = alt;
    ein.maxLength = { notiz: 500, beschreibung: 500, bezeichnung: 80 }[feld] || 190;
    ein.setAttribute("aria-label", knopf.title || knopf.textContent.trim());
    if (feld === "stand") ein.type = "date";
    if (knopf.dataset.beispiel) ein.placeholder = knopf.dataset.beispiel;
    if (knopf.dataset.einzeln) ein.value = deute(knopf.dataset.datei).version;
    knopf.hidden = true;
    knopf.after(ein);
    ein.focus();
    if (feld !== "stand") ein.select();
    let fertig = false;
    const zurueck = () => { fertig = true; ein.remove(); knopf.hidden = false; };
    const sichern = async () => {
      if (fertig) return;
      const neu = ein.value.trim();
      const pflicht = feld !== "notiz" && feld !== "beschreibung";
      if (neu === alt || (pflicht && !neu)) { zurueck(); return; }
      fertig = true;
      const daten = knopf.dataset.einzeln
        ? { was: "dokument_zuordnen", dokument: knopf.dataset.einzeln, name: deute(knopf.dataset.datei).name, bezeichnung: neu }
        : { ...halter.dataset, [feld]: neu };
      const j = await aktion(daten);
      if (!j) { fertig = false; ein.focus(); return; }
      if (j.meldung) sessionStorage.setItem("gedaechtnis.meldung", j.meldung);
      if (j.s !== undefined) oeffnen(j.s, j.v); else location.reload();
    };
    ein.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); sichern(); }
      if (ev.key === "Escape") { ev.stopPropagation(); zurueck(); knopf.focus(); }
    });
    // Beim Verlassen: Geändertes sichern. Eine Version für ein Dokument ohne
    // Version erst mit Enter — dort steht schon ein Vorschlag.
    ein.addEventListener("blur", () => { if (knopf.dataset.einzeln) { if (!fertig) zurueck(); } else sichern(); });
  }));

  // --- Freigabe -----------------------------------------------------------
  $("[data-freigabe-setzen]")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.currentTarget, plaetze = {};
    $$("select", f).forEach((s) => { if (s.name.startsWith("p:")) plaetze[s.name.slice(2)] = s.value; });
    const j = await aktion({ was: "freigabe_setzen", id: f.dataset.freigabeSetzen, alle: f.elements.alle.value, plaetze });
    if (!j) return;
    if (j.meldung) sessionStorage.setItem("gedaechtnis.meldung", j.meldung);
    oeffnen();
  });

  // --- Hochladen ------------------------------------------------------------
  const wahl = $("#dateiwahl"), fenster = $("#hochladen");
  const form = $("form", fenster), el = form.elements, texte = fenster.dataset;
  const ziele = JSON.parse(texte.ziele);
  const feste = $("main").dataset.dokument || "";  // auf der Seite eines Dokuments: dieses
  let dateien = [], vorgabe = {};
  ziele.forEach((z) => el.ziel.add(new Option(z.name, z.id)));

  $$("[data-hochladen]").forEach((b) => b.addEventListener("click", () => {
    vorgabe = { ziel: b.dataset.hochladen, bezeichnung: b.dataset.bezeichnung };
    wahl.value = "";
    wahl.multiple = !vorgabe.ziel;  // eine Version ist eine Datei
    wahl.click();
  }));
  wahl.addEventListener("change", () => { if (wahl.files.length) fragen([...wahl.files]); });
  // Fallen lassen geht auf der ganzen Seite — sonst öffnete der Browser die Datei.
  const ueber = (an) => document.body.classList.toggle("ueber", an);
  document.addEventListener("dragover", (ev) => { ev.preventDefault(); if (!$("dialog[open]")) ueber(true); });
  document.addEventListener("dragleave", (ev) => { if (!ev.relatedTarget) ueber(false); });
  document.addEventListener("drop", (ev) => {
    ev.preventDefault();
    ueber(false);
    if ($("dialog[open]") || !ev.dataTransfer?.files.length) return;
    vorgabe = { ziel: feste };
    fragen([...ev.dataTransfer.files]);
  });

  const ziel = () => ziele.find((z) => z.id === el.ziel.value);
  const gemeint = () => ziel()?.versionen.find((v) => v.name.toLowerCase() === el.bezeichnung.value.trim().toLowerCase());

  function fragen(neue) {
    dateien = neue;
    const liste = $(".dateien-wahl", form);
    liste.replaceChildren(...dateien.map((d) => {
      const li = document.createElement("li");
      li.textContent = d.name;
      const art = (d.name.match(/\.[A-Za-z0-9]+$/) || [""])[0].toLowerCase();
      const grund = d.size > Number(texte.mb) * 1048576 ? texte.tGross
        : !texte.endungen.split(",").includes(art) ? texte.tArt : "";
      if (grund) {
        const s = document.createElement("span");
        s.className = "marke fehler";
        s.textContent = " " + grund;
        li.append(s);
        d.untauglich = true;
      }
      return li;
    }));
    dateien = dateien.filter((d) => !d.untauglich);
    $("button.haupt", form).disabled = !dateien.length;
    $(".meldung", form).hidden = true;
    const g = deute((dateien[0] || neue[0]).name);
    // Gehört es zu etwas Vorhandenem? Der Name ohne Version entscheidet.
    const k = schluessel((dateien[0] || neue[0]).name);
    const passend = dateien.length > 1 ? "" : vorgabe.ziel || (k && ziele.find((z) => schluessel(z.name) === k
      || z.dateien.some((d) => schluessel(d) === k))?.id) || "";
    if (passend) el.ziel.value = passend;
    el.art.value = passend ? "version" : "neu";
    el.name.value = g.name;
    el.name.dataset.vorschlag = g.name;
    el.notiz.value = "";
    el.benutzen.checked = true;
    el.bezeichnung.value = vorgabe.bezeichnung || g.version;
    el.bezeichnung.dataset.vorschlag = vorgabe.bezeichnung || g.version;
    el.bezeichnung.dataset.selbst = "";
    zielGewaehlt();
    fenster.showModal();
    (dateien.length > 1 ? el.freigabe : el.art.value === "neu" ? el.name : el.bezeichnung).focus();
  }

  function zielGewaehlt() {
    const z = ziel();
    if (el.art.value === "version" && z && !el.bezeichnung.dataset.selbst) {
      el.bezeichnung.value = el.bezeichnung.dataset.vorschlag || naechste(z.bezeichnung);
      if (!z.versionen.length) el.alt.value = deute(z.name).version || "1.0";
    }
    zeigen();
  }

  function zeigen() {
    const viele = dateien.length > 1;  // jede wird ein eigenes Dokument
    const art = viele ? "neu" : el.art.value, z = ziel(), da = art === "version" && gemeint();
    const version = art === "version" || (!viele && !!el.bezeichnung.value.trim());
    const an = {
      mehrere: viele, ziele: !viele && ziele.length > 0, neu: !viele && art === "neu", fassung: !viele,
      alt: art === "version" && z && !z.versionen.length, notiz: version && !da, da: !!da,
      benutzen: art === "version" && (!da || da.entwurf), freigabe: art === "neu",
    };
    $$("[data-zeige]", form).forEach((e) => { e.hidden = !an[e.dataset.zeige]; });
    el.ziel.disabled = art !== "version";
    el.bezeichnung.required = art === "version";
    el.alt.required = !!an.alt;
    el.name.required = an.neu;
    if (da) $("[data-zeige=da]", form).textContent = texte.tDa.replace("{v}", da.name);
  }
  $$("[name=art], [name=ziel]", form).forEach((e) => e.addEventListener("change", zielGewaehlt));
  el.bezeichnung.addEventListener("input", () => { el.bezeichnung.dataset.selbst = "1"; zeigen(); });

  async function laden(datei, name, version) {
    melden(texte.tLaedt.replace("{name}", datei.name));
    try {
      const r = await fetch(basis + "dokument?sprache=" + sprache + (version ? "&allein=1&version=" + version : ""), {
        method: "POST", body: datei, credentials: "same-origin",
        headers: { "X-OTA-Ansicht": "1", "X-Dateiname": encodeURIComponent(name),
                   "Content-Type": "application/octet-stream" },
      });
      const j = await r.json().catch(() => ({}));
      return r.ok && j.ok ? j : { fehler: j.meldung || j.detail || datei.name + ": " + document.body.dataset.fehler };
    } catch (e) {
      return { fehler: datei.name + ": " + document.body.dataset.fehler };
    }
  }

  // Meldungen über den Seitenwechsel retten.
  function merken(gut, fehler) {
    sessionStorage.setItem("gedaechtnis.meldung", [...fehler, ...gut].join(" · "));
    if (fehler.length) sessionStorage.setItem("gedaechtnis.fehler", "1");
  }

  async function hochladen() {
    const viele = dateien.length > 1;
    const art = viele ? "neu" : el.art.value, bezeichnung = viele ? "" : el.bezeichnung.value.trim();
    const gut = [], fehler = [];
    const frei = el.freigabe.value;
    const freigeben = (id) => frei && aktion({ was: "freigabe_setzen", id,
      alle: frei === "alle" ? "neueste" : "", plaetze: frei === "alle" ? {} : { [frei]: "neueste" } });
    if (art === "neu" && !bezeichnung) {
      let letzte = "";
      for (const d of dateien) {
        const endung = d.name.match(/\.[A-Za-z0-9]+$/)[0];
        const umbenannt = !viele && el.name.value.trim() !== el.name.dataset.vorschlag;
        const j = await laden(d, umbenannt ? el.name.value.trim() + endung : d.name, "");
        if (j.fehler) { fehler.push(j.fehler); continue; }
        gut.push(j.meldung);
        letzte = j.id;
        await freigeben("d:" + j.id);
      }
      if (!gut.length) { melden(fehler.join(" · "), true); return; }
      merken(gut, fehler);
      oeffnen(dateien.length === 1 ? "_dok:" + letzte : "_dokumente");
      return;
    }
    const z = ziel();
    const v = await aktion({
      was: "vorbereiten", ziel: art === "version" ? z.id : "", bezeichnung, notiz: el.notiz.value,
      name: art === "version" ? deute(z.name).name : el.name.value.trim(), alt: el.alt.value,
    });
    if (!v) return;
    const j = await laden(dateien[0], dateien[0].name, v.version);
    if (j.fehler) fehler.push(j.fehler); else gut.push(j.meldung);
    if (!gut.length) {
      // Nichts angekommen: keine leere Hülle stehen lassen.
      if (v.neu === "bib") await aktion({ was: "bib_loeschen", bib: v.bib });
      if (v.neu === "version") await aktion({ was: "version_loeschen", version: v.version });
      melden(fehler.join(" · "), true);
      return;
    }
    if (v.hinweis) gut.push(v.hinweis);
    if (v.neu === "bib") await freigeben("b:" + v.bib);
    if (v.entwurf && el.benutzen.checked) {
      const a = await aktion({ was: "version_veroeffentlichen", version: v.version, bald: true });
      if (a?.meldung) gut.push(a.meldung);
    }
    merken(gut, fehler);
    oeffnen("_bib:" + v.bib, v.version);
  }
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const knopf = $("button.haupt", form);
    knopf.disabled = true;
    await hochladen();
    knopf.disabled = false;
  });
});
