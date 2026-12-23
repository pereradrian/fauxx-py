// Presses "accept" on a page's cookie banner, as a visitor would. Runs only in the decoy tab, and only when the dashboard's
// setting asks for it: the consent is the persona's, and is deleted with its cookies. Answers whether it pressed something.
"use strict";
(() => {
  // the accept buttons of the usual consent tools
  const KNOWN = ["#onetrust-accept-btn-handler", "#didomi-notice-agree-button", ".fc-cta-consent", ".qc-cmp2-summary-buttons button[mode=primary]",
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll", "#CybotCookiebotDialogBodyButtonAccept", "button.sp_choice_type_11",
    "[data-testid=uc-accept-all-button]", "#truste-consent-button", ".cmpboxbtnyes", "#cmpwelcomebtnyes a", ".iubenda-cs-accept-btn",
    ".cky-btn-accept", ".cmplz-accept", "#axeptio_btn_acceptAll", "#tarteaucitronPersonalize2", "#wt-cli-accept-all-btn", ".cc-allow",
    ".osano-cm-accept-all", "#ez-accept-all", "#bnp_btn_accept", "#L2AGLb", "form[action*=consent] button[name=agree]"];
  const ACCEPT = new RegExp("^(" + [
    "(i )?(accept|allow|agree to|agree)( all)?( the)?( cookies)?( (and|&) (close|continue)( reading)?)?|got it",
    "(acept(ar|o|a)|permitir|consentir)( (tod[oa]s?|todo))?( las)?( cookies)?( y (cerrar|cierro|continuar|continúo|continuo|seguir|sigo)( (navegando|leyendo))?)?|(estoy )?de acuerdo",
    "(j'accepte|(tout )?accepter|autoriser)( tout| tous)?( les)?( cookies)?( et (fermer|continuer|je continue)( ma lecture)?)?",
    "(принять|принимаю|разрешить)( все)?( (cookie|cookies|куки))?( и (закрыть|продолжить))?|согласен|согласиться"
  ].join("|") + ")( (for free|gratis|gratuitement|бесплатно))?$", "i");
  const ABOUT = /cookie|consent|privacidad|privacy|vie privée|traceurs|куки|конфиденциальност/i;

  const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== "hidden"; };
  const roots = [document];
  for (const e of document.querySelectorAll("*")) if (e.openOrClosedShadowRoot) roots.push(e.openOrClosedShadowRoot);
  const press = (e) => { e.click(); return true; };

  for (const root of roots) {
    for (const e of root.querySelectorAll(KNOWN.join(","))) if (shown(e)) return press(e);
  }
  for (const root of roots) {
    for (const e of root.querySelectorAll("button, [role=button], a, input[type=button], input[type=submit]")) {
      const text = (e.innerText || e.value || "").replace(/\s+/g, " ").replace(/[\s.!✓✔×]+$/, "").trim();
      if (text.length > 45 || !ACCEPT.test(text) || !shown(e)) continue;
      // only inside a box that talks about cookies and is no more than a box
      let box = e;
      for (let i = 0; i < 8 && box; i++, box = box.parentElement) {
        const words = box.innerText || "";
        if (words.length > 5000) break;
        if (words.length > 60 && ABOUT.test(words)) return press(e);
      }
    }
  }
  return false;
})();
