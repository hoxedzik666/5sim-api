/* charli3vintage77 — i18n */
(function () {
  const _T = {
    pl: {
      /* nav */
      nav_generator:   'Generator',
      nav_accounts:    'Baza kont',
      nav_logout:      'Wyloguj',

      /* login */
      login_h1:        'Witaj z powrotem',
      login_sub:       'Wprowadź hasło, aby uzyskać dostęp',
      login_label:     'Hasło dostępu',
      login_btn:       'Zaloguj się',
      login_footer:    'charli3vintage77 — transaction panel',

      /* login 2FA */
      totp_setup_h1:   'Skonfiguruj Google Authenticator',
      totp_setup_sub:  'Weryfikacja dwuetapowa nie jest jeszcze skonfigurowana. Zrób to teraz, żeby się zalogować.',
      totp_h1:         'Weryfikacja dwuetapowa',
      totp_sub:        'Wpisz 6-cyfrowy kod z aplikacji Google Authenticator.',
      totp_step1:      'Otwórz Google Authenticator i wybierz „+”.',
      totp_step2:      'Zeskanuj kod QR albo wpisz klucz ręcznie.',
      totp_step3:      'Wpisz poniżej kod, który pokaże aplikacja.',
      totp_manual_key: 'Klucz do wpisania ręcznie',
      totp_label:      'Kod z aplikacji',
      totp_setup_btn:  'Potwierdź i zaloguj',
      totp_btn:        'Zweryfikuj',
      totp_cancel:     'Anuluj i wróć do logowania',

      /* dashboard */
      dash_h1:         'Generowanie konta Telegram',
      dash_sub:        'Kupuje numer, rejestruje konto, zapisuje sesję i dane w bazie',
      dash_country:    'Kraj numeru',
      dash_action:     'Akcja',

      /* country section */
      ctrl_search_ph:       'Szukaj kraju...',
      sort_cheapest:        'Najtańsze',
      sort_priciest:        'Najdroższe',
      qty_unit:             'szt.',
      no_countries:         'Brak dostępnych krajów',
      err_balance:          'Błąd salda',
      tg_warning_html:      'Brak <strong>TELETHON_API_ID</strong> lub <strong>TELETHON_API_HASH</strong> w <code>.env</code>',

      /* dashboard JS messages */
      err_no_country:       '✗ Wybierz kraj',
      err_server:           'Błąd serwera',
      err_load_countries:   '✗ Błąd ładowania krajów',
      sse_broken:           '⚠️ Połączenie SSE przerwane',
      sent_input_lbl:       '→ Wysłano',
      acc_id_lbl:           'ID konta',

      /* dashboard forms */
      form_send:       'Wyślij',
      form_app_hint:   '📱 Telegram wysłał kod do <strong>aktywnej sesji w aplikacji</strong>. Otwórz Telegram i przepisz kod.',
      form_app_label:  'Kod z aplikacji Telegram',
      form_app_ph:     'np. 12345',
      form_sms_hint:   '⏳ Polling 5SIM co 5s... Masz już kod? Wpisz go ręcznie — nie musisz czekać.',
      form_sms_label:  'Kod SMS (wpisz ręcznie jeśli go masz)',
      form_sms_ph:     'np. 12345',
      form_email_hint: '📧 Telegram wysłał kod na email: <strong id="emailHint">wizzair</strong>',
      form_email_label:'Kod z emaila',
      form_2fa_hint:   '🔒 Konto ma włączone Cloud Password (2FA)',
      form_2fa_label:  'Hasło 2FA',
      form_2fa_ph:     'Hasło 2FA…',
      dash_success:    'Konto Telegram zarejestrowane!',
      dash_phone_lbl:  'Zakupiony numer',

      /* accounts page */
      acc_h1:          'Baza kont Telegram',
      acc_sub:         'Zarządzaj kontami, dodaj ręcznie lub wyczyść czaty',
      acc_refresh:     'Odśwież',
      acc_add_sec:     'Dodaj konto ręcznie',
      acc_add_title:   'Zaloguj konto przez numer telefonu',
      acc_add_ph:      '+48123456789',
      acc_login_btn:   'Zaloguj',

      /* session import section */
      import_sec_lbl:       'Importuj sesje z folderu sessions/',
      import_panel_title:   'Wczytaj zapisane pliki sesji i zaloguj konta',
      scan_btn_lbl:         '🔍 Skanuj folder sessions/',
      no_session_files:     'Brak plików .json w folderze sessions/',
      found_files_lbl:      'Znalezione pliki',
      import_btn_lbl:       '↩ Importuj',
      importing_lbl:        '⏳ Importuję...',
      imported_lbl:         '✅ Zaimportowano',
      import_ok_title:      '✅ Zaimportowano!',
      ml_success_hdr:       '✅ Konto dodane!',

      /* manual login forms (accounts.html) */
      ml_app_hint:     '📱 Kod w aplikacji Telegram — przepisz go poniżej',
      ml_app_label:    'Kod z aplikacji',
      ml_sms_hint:     '💬 Wpisz kod SMS gdy przyjdzie',
      ml_sms_label:    'Kod SMS',
      ml_email_label:  'Kod z emaila',
      ml_2fa_hint:     '🔒 Konto ma 2FA Cloud Password',
      ml_2fa_label:    'Hasło 2FA',
      ml_success:      '✅ Konto dodane!',
      ml_send:         'Wyślij',
      ml_email_lbl2:   'Kod z emaila',
      ml_email_hint2:  '📧 Kod z emaila:',
      ml_2fa_hint2:    '🔒 Konto ma 2FA Cloud Password',
      ml_2fa_lbl2:     'Hasło 2FA',
      ml_2fa_ph2:      'Hasło 2FA…',

      /* accounts JS messages */
      err_enter_phone: 'Podaj numer telefonu',
      delete_confirm:  'Usunąć konto z bazy? (Sesja nie jest kasowana)',
      err_scan_prefix: 'Błąd skanowania',
      err_prefix:      'Błąd',
      copied_link:     '✅ Skopiowano!',
      listed_msg:      'Wystawiono! Link skopiowany do schowka:\n',
      badge_active:    'aktywne',
      badge_2fa_yes:   'TAK',
      prep_clean_msg:  'Przygotowuję czyszczenie konta',
      sent_type_lbl:   '→ Wysłano',

      /* table headers */
      th_id:           'ID',
      th_phone:        'Nr telefonu',
      th_country:      'Kraj',
      th_2fa:          '2FA',
      th_email:        'Email 2FA',
      th_pwd:          'Hasło 2FA',
      th_api_id:       'API ID',
      th_api_hash:     'API Hash',
      th_status:       'Status',
      th_added:        'Dodano',
      th_actions:      'Akcje',

      /* action buttons (in JS render) */
      btn_clean:       '🗑️ Wyczyść',
      btn_api:         '🔑 API',
      btn_api_set:     '🔑 API ✓',
      btn_sell:        '🏷️ Wystaw',
      btn_copy_link:   '🔗 Skopiuj link',
      btn_del:         '✕',

      /* API modal */
      api_title:       'Przypisz API ID & Hash',
      api_desc:        'Te dane zostaną dołączone do pliku sesji podczas sprzedaży konta. Pozostaw puste aby użyć globalnych poświadczeń panelu.',
      api_id_label:    'Telegram API ID',
      api_hash_label:  'Telegram API Hash',
      api_cancel:      'Anuluj',
      api_save:        'Zapisz',

      /* clean modal */
      clean_title:     '🗑️ Usuń wszystkie czaty & grupy',
      clean_close:     'Zamknij',

      /* empty state */
      empty:           'Brak kont w bazie. Dodaj pierwsze konto!',

      /* sell page */
      sell_badge:           'transaction panel — transfer',
      sell_left_title:      'Dane konta',
      sell_left_sub:        'Bot jest gotowy — czeka na Twoje logowanie w Telegramie',
      sell_phone:           'Numer telefonu',
      sell_2fa_pwd:         'Hasło 2FA (Cloud Password)',
      sell_no_2fa:          'Brak hasła 2FA',
      sell_email:           'Email do 2FA',
      sell_info_title:      'Co teraz zrobić?',
      sell_info_s1:         'Otwórz Telegram i wpisz numer telefonu z lewej',
      sell_info_s2:         'Wpisz hasło 2FA jeśli Telegram tego wymaga',
      sell_info_s3:         'Kod pojawi się tutaj automatycznie — nic więcej nie klikaj',
      sell_restart_btn:     'Uruchom ponownie',
      sell_code_lbl:        'Twój kod weryfikacyjny',
      sell_code_copy:       'Kopiuj kod',
      sell_right_title:     'Status transferu',
      sell_right_sub:       'Postęp odczytywania kodu i przekazania konta',
      sell_st_send:         'Oczekiwanie na kod od Telegrama',
      sell_st_read:         'Kod przechwycony',
      sell_st_wait:         'Oczekiwanie na logowanie kupującego',
      sell_st_clean:        'Czyszczenie historii i wylogowanie',
      sell_st_done:         'Zakończono',
      sell_alt_lbl:         'Alternatywa — pobierz plik sesji bezpośrednio',
      sell_session_btn:     'Pobierz plik sesji',
      sell_alt_note:        'Pobiera obecną sesję, unieważnia pozostałe, usuwa z naszego systemu.',
      sell_done_title:      'Transfer zakończony!',
      sell_done_sub:        'Sesja panelu usunięta. Konto należy do kupującego.',

      /* sell JS messages */
      sell_sse_broken:      '⚠️ Połączenie SSE przerwane — czekam...',
      sell_no_session:      'Brak sesji — skorzystaj z alternatywnego pobrania poniżej lub skontaktuj się ze sprzedającym.',
      sell_valid_for:       'Ważny jeszcze',
      sell_expired:         'Kod wygasł',
      sell_code_used:       'Kod nieważny — kupujący zalogowany',
      sell_preparing:       '⏳ Przygotowywanie pliku sesji...',
      sell_downloaded:      '✅ Plik sesji pobrany. Pozostałe sesje unieważnione, rekord usunięty.',
      sell_code_cap:        '🔑 Kod przechwycony',

      /* misc */
      copy:            'Kopiuj',
      copied:          '✓ OK',
      price_unavail:   'brak',
    },

    en: {
      /* nav */
      nav_generator:   'Generator',
      nav_accounts:    'Accounts',
      nav_logout:      'Logout',

      /* login */
      login_h1:        'Welcome back',
      login_sub:       'Enter your password to access the panel',
      login_label:     'Access password',
      login_btn:       'Sign in',
      login_footer:    'charli3vintage77 — transaction panel',

      /* login 2FA */
      totp_setup_h1:   'Set up Google Authenticator',
      totp_setup_sub:  'Two-step verification is not set up yet. Set it up now to sign in.',
      totp_h1:         'Two-step verification',
      totp_sub:        'Enter the 6-digit code from Google Authenticator.',
      totp_step1:      'Open Google Authenticator and tap “+”.',
      totp_step2:      'Scan the QR code or enter the key manually.',
      totp_step3:      'Enter the code the app shows below.',
      totp_manual_key: 'Key for manual entry',
      totp_label:      'Code from the app',
      totp_setup_btn:  'Confirm and sign in',
      totp_btn:        'Verify',
      totp_cancel:     'Cancel and go back to sign-in',

      /* dashboard */
      dash_h1:         'Telegram Account Generation',
      dash_sub:        'Buys number, registers account, saves session and data to database',
      dash_country:    'Number country',
      dash_action:     'Action',

      /* country section */
      ctrl_search_ph:       'Search country...',
      sort_cheapest:        'Cheapest',
      sort_priciest:        'Most expensive',
      qty_unit:             'pcs.',
      no_countries:         'No countries available',
      err_balance:          'Balance error',
      tg_warning_html:      'Missing <strong>TELETHON_API_ID</strong> or <strong>TELETHON_API_HASH</strong> in <code>.env</code>',

      /* dashboard JS messages */
      err_no_country:       '✗ Select a country',
      err_server:           'Server error',
      err_load_countries:   '✗ Failed to load countries',
      sse_broken:           '⚠️ SSE connection lost',
      sent_input_lbl:       '→ Sent',
      acc_id_lbl:           'Account ID',

      /* dashboard forms */
      form_send:       'Send',
      form_app_hint:   '📱 Telegram sent the code to your <strong>active app session</strong>. Open Telegram and enter the code.',
      form_app_label:  'Code from Telegram app',
      form_app_ph:     'e.g. 12345',
      form_sms_hint:   '⏳ Polling 5SIM every 5s… Got the code already? Enter it manually.',
      form_sms_label:  'SMS code (enter manually if you have it)',
      form_sms_ph:     'e.g. 12345',
      form_email_hint: '📧 Telegram sent the code to email: <strong id="emailHint">wizzair</strong>',
      form_email_label:'Email code',
      form_2fa_hint:   '🔒 Account has Cloud Password (2FA) enabled',
      form_2fa_label:  '2FA Password',
      form_2fa_ph:     '2FA Password…',
      dash_success:    'Telegram account registered!',
      dash_phone_lbl:  'Purchased number',

      /* accounts page */
      acc_h1:          'Telegram Account Database',
      acc_sub:         'Manage accounts, add manually or clear chats',
      acc_refresh:     'Refresh',
      acc_add_sec:     'Add account manually',
      acc_add_title:   'Login account using phone number',
      acc_add_ph:      '+48123456789',
      acc_login_btn:   'Login',

      /* session import section */
      import_sec_lbl:       'Import sessions from sessions/ folder',
      import_panel_title:   'Load saved session files and import accounts',
      scan_btn_lbl:         '🔍 Scan sessions/ folder',
      no_session_files:     'No .json files found in sessions/ folder',
      found_files_lbl:      'Found files',
      import_btn_lbl:       '↩ Import',
      importing_lbl:        '⏳ Importing...',
      imported_lbl:         '✅ Imported',
      import_ok_title:      '✅ Imported!',
      ml_success_hdr:       '✅ Account added!',

      /* manual login forms (accounts.html) */
      ml_app_hint:     '📱 Code sent to Telegram app — enter it below',
      ml_app_label:    'Code from app',
      ml_sms_hint:     '💬 Enter the SMS code when it arrives',
      ml_sms_label:    'SMS code',
      ml_email_label:  'Email code',
      ml_2fa_hint:     '🔒 Account has 2FA Cloud Password',
      ml_2fa_label:    '2FA Password',
      ml_success:      '✅ Account added!',
      ml_send:         'Send',
      ml_email_lbl2:   'Email code',
      ml_email_hint2:  '📧 Code from email:',
      ml_2fa_hint2:    '🔒 Account has 2FA Cloud Password',
      ml_2fa_lbl2:     '2FA Password',
      ml_2fa_ph2:      '2FA Password…',

      /* accounts JS messages */
      err_enter_phone: 'Enter a phone number',
      delete_confirm:  'Delete account from database? (Session is not deleted)',
      err_scan_prefix: 'Scan error',
      err_prefix:      'Error',
      copied_link:     '✅ Copied!',
      listed_msg:      'Listed! Link copied to clipboard:\n',
      badge_active:    'active',
      badge_2fa_yes:   'YES',
      prep_clean_msg:  'Preparing cleanup for account',
      sent_type_lbl:   '→ Sent',

      /* table headers */
      th_id:           'ID',
      th_phone:        'Phone number',
      th_country:      'Country',
      th_2fa:          '2FA',
      th_email:        '2FA Email',
      th_pwd:          '2FA Password',
      th_api_id:       'API ID',
      th_api_hash:     'API Hash',
      th_status:       'Status',
      th_added:        'Added',
      th_actions:      'Actions',

      /* action buttons */
      btn_clean:       '🗑️ Clear',
      btn_api:         '🔑 API',
      btn_api_set:     '🔑 API ✓',
      btn_sell:        '🏷️ List',
      btn_copy_link:   '🔗 Copy link',
      btn_del:         '✕',

      /* API modal */
      api_title:       'Assign API ID & Hash',
      api_desc:        'These credentials will be included in the session file during account sale. Leave empty to use the panel\'s global credentials.',
      api_id_label:    'Telegram API ID',
      api_hash_label:  'Telegram API Hash',
      api_cancel:      'Cancel',
      api_save:        'Save',

      /* clean modal */
      clean_title:     '🗑️ Delete all chats & groups',
      clean_close:     'Close',

      /* empty state */
      empty:           'No accounts in the database. Add your first account!',

      /* sell page */
      sell_badge:           'transaction panel — transfer',
      sell_left_title:      'Account credentials',
      sell_left_sub:        'Bot is ready — waiting for your Telegram login',
      sell_phone:           'Phone number',
      sell_2fa_pwd:         '2FA Password (Cloud Password)',
      sell_no_2fa:          'No 2FA password',
      sell_email:           '2FA Email',
      sell_info_title:      'What to do now?',
      sell_info_s1:         'Open Telegram and enter the phone number on the left',
      sell_info_s2:         'Enter 2FA password if Telegram asks for it',
      sell_info_s3:         'Code will appear here automatically — no need to click anything',
      sell_restart_btn:     'Restart monitoring',
      sell_code_lbl:        'Your verification code',
      sell_code_copy:       'Copy code',
      sell_right_title:     'Transfer status',
      sell_right_sub:       'Progress of code retrieval and account transfer',
      sell_st_send:         'Waiting for code from Telegram',
      sell_st_read:         'Code intercepted',
      sell_st_wait:         'Waiting for buyer login',
      sell_st_clean:        'Clearing history and logging out',
      sell_st_done:         'Completed',
      sell_alt_lbl:         'Alternative — download session file directly',
      sell_session_btn:     'Download session file',
      sell_alt_note:        'Downloads current session, revokes others, removes from our system.',
      sell_done_title:      'Transfer complete!',
      sell_done_sub:        'Panel session removed. Account belongs to the buyer.',

      /* sell JS messages */
      sell_sse_broken:      '⚠️ SSE connection broken — waiting...',
      sell_no_session:      'No session found — use the alternative download below or contact the seller.',
      sell_valid_for:       'Valid for',
      sell_expired:         'Code expired',
      sell_code_used:       'Code used — buyer logged in',
      sell_preparing:       '⏳ Preparing session file...',
      sell_downloaded:      '✅ Session file downloaded. Other sessions revoked, record deleted.',
      sell_code_cap:        '🔑 Code intercepted',

      /* misc */
      copy:            'Copy',
      copied:          '✓ OK',
      price_unavail:   'n/a',
    },
  };

  window._lang = localStorage.getItem('cv77_lang') || 'pl';

  window.t = function (key) {
    return (_T[window._lang] || _T.pl)[key] ?? (_T.pl[key] ?? key);
  };

  window.setLang = function (lang) {
    if (!_T[lang]) return;
    window._lang = lang;
    localStorage.setItem('cv77_lang', lang);

    /* text nodes */
    document.querySelectorAll('[data-i18n]').forEach(el => {
      el.textContent = window.t(el.dataset.i18n);
    });
    /* innerHTML (for entries with <strong>/<em>/<code>) */
    document.querySelectorAll('[data-i18n-html]').forEach(el => {
      el.innerHTML = window.t(el.dataset.i18nHtml);
    });
    /* placeholders */
    document.querySelectorAll('[data-i18n-ph]').forEach(el => {
      el.placeholder = window.t(el.dataset.i18nPh);
    });
    /* lang toggle buttons */
    document.querySelectorAll('.lang-btn').forEach(b => {
      b.textContent = lang === 'pl' ? '🇬🇧 EN' : '🇵🇱 PL';
    });
    /* re-render JS-driven content */
    if (typeof loadAccounts === 'function') loadAccounts();
    if (typeof _applyFilter === 'function') _applyFilter();
  };

  window.toggleLang = function () {
    window.setLang(window._lang === 'pl' ? 'en' : 'pl');
  };

  /* auto-apply on DOMContentLoaded */
  document.addEventListener('DOMContentLoaded', function () {
    window.setLang(window._lang);
  });
})();
