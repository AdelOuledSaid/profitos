from profitos.runtime import *
from profitos.plan_limits import feature_enabled, PLAN_LIMITS
from profitos.feature_access import requires_feature, requires_paid_plan, current_plan_is_paid, _deny_paid_feature
from profitos.plan_usage import quota_state, record_usage
from profitos.weinvoice import (
    is_configured as weinvoice_is_configured,
    test_connection_and_store_status as weinvoice_test_connection,
    onboard_company_and_store_status as weinvoice_onboard_company,
    refresh_onboarding_status_and_store as weinvoice_refresh_status,
    verify_webhook_signature as weinvoice_verify_webhook,
    handle_onboarding_webhook as weinvoice_handle_webhook,
    handle_invoice_status_webhook as weinvoice_handle_invoice_status_webhook,
    record_formal_agreement as weinvoice_record_agreement,
    WeInvoiceWebhookError,
    get_entity_settings as weinvoice_entity_settings,
)
import io
from profitos.accounting import paris_today



def register(app):
    @app.route('/')
    def home():
        if not session.get('user_id'):
            return render_template('landing.html')
        return _home_dashboard()

    @app.route('/aide')
    def help_center():
        """Guide utilisateur public (généré depuis docs/guide-utilisateur.md par
        scripts/build_help.py)."""
        return render_template('help.html')

    @app.route('/mentions-legales')
    def legal_notice():
        return _legal('mentions')

    def _support_email():
        return ((os.environ.get('LEGAL_CONTACT_EMAIL') or os.environ.get('DEMO_REPLY_EMAIL') or '').strip()
                or 'contact@veqalio.com')
    app.jinja_env.globals['support_email']=_support_email
    from profitos.legal import is_prelaunch as _is_prelaunch
    app.jinja_env.globals['prelaunch']=_is_prelaunch

    def _legal(page):
        from profitos.legal import legal_identity, SUBPROCESSORS, RETENTION
        return render_template('legal.html', legal_page=page, legal=legal_identity(),
                               subprocessors=SUBPROCESSORS, retention=RETENTION)

    @app.route('/politique-confidentialite')
    def privacy_policy():
        return _legal('privacy')

    @app.route('/cgu')
    def terms_of_use():
        return _legal('cgu')

    @app.route('/cgv')
    def terms_of_sale():
        return _legal('cgv')

    @requires_active_plan
    def _home_dashboard():
        from profitos.entities import current_entity_id
        eid=current_entity_id()
        ef='entity_id=?' if eid else 'entity_id IS NULL'
        ep=(eid,) if eid else ()
        # Créances : vue unique factures émises + factures importées (profitos/receivables.py).
        from profitos.receivables import open_receivables, summarize, detail_url
        c=cx()
        overdue_rows=[r for r in open_receivables(c,eid) if r['overdue']]
        recover=summarize(overdue_rows)['overdue_due']
        save=c.execute(f"SELECT COALESCE(SUM(value),0) t FROM opportunities WHERE type='SAVE' AND status='OPEN' AND {ef}",ep).fetchone()['t']; grow=c.execute("SELECT COUNT(*) c FROM opportunities WHERE type='GROW' AND status='OPEN'").fetchone()['c']; pending=c.execute("SELECT COUNT(*) c FROM actions WHERE status='PENDING'").fetchone()['c']; verified=c.execute("SELECT COALESCE(SUM(amount),0) t FROM outcomes WHERE verified=1").fetchone()['t']
        top=[{'id':r['id'],'title':r['invoice_number'] or 'Facture','subtitle':r['customer'],'value':r['outstanding'],'score':r['score'],'type':'RECOVER',
              'url':detail_url(r),'source_label':r['source_label']} for r in sorted(overdue_rows,key=lambda x:x['score'],reverse=True)[:3]]
        top+=[dict(x) for x in c.execute(f"SELECT id,title,'' subtitle,value,score,'SAVE' type FROM opportunities WHERE type='SAVE' AND status='OPEN' AND {ef} ORDER BY score DESC LIMIT 2",ep).fetchall()]
        top+=[dict(x) for x in c.execute("SELECT id,title,buyer subtitle,0 value,score,'GROW' type FROM opportunities WHERE type='GROW' AND status='OPEN' ORDER BY score DESC LIMIT 3").fetchall()]
        entity_key=str(eid) if eid else '__ROOT__'
        snaps=c.execute('SELECT * FROM dso_entity_snapshots WHERE entity_key=? ORDER BY snapshot_date ASC LIMIT 30',(entity_key,)).fetchall()
        # Backward compatibility for installations whose historical root snapshots
        # predate the entity-scoped table.
        if not snaps and not eid:
            snaps=c.execute('SELECT * FROM dso_snapshots ORDER BY snapshot_date ASC LIMIT 30').fetchall()
        c.close(); top.sort(key=lambda x:x['score'],reverse=True)
        recent_snaps=list(snaps)[-12:]
        dso_values=[s['avg_days_overdue'] or 0 for s in recent_snaps]
        dso_svg=sparkline_svg(dso_values,width=900,height=72,stretch=True) if len(dso_values)>=2 else None
        dso_period=(fr_date(str(recent_snaps[0]['snapshot_date'])[:10]),fr_date(str(recent_snaps[-1]['snapshot_date'])[:10])) if len(recent_snaps)>=2 else None
        dso_current=round(dso_values[-1]) if dso_values else None
        dso_delta=round(dso_values[-1]-dso_values[-2]) if len(dso_values)>=2 else None
        try: sector_benchmark=sector_dso_benchmark(session['org_id']) if dso_current is not None else None
        except Exception: sector_benchmark=None
        # Un rôle ne voit que les modules auxquels il a accès (ex. un Commercial ne voit pas RECOVER/SAVE).
        top=[r for r in top if can_access(KIND_TO_AREA.get(r['type'],''))]

        # Checklist d'onboarding — calculée à la volée depuis les données existantes,
        # pas de table dédiée : toujours synchronisée avec la réalité.
        c2=cx()
        from profitos.company_profile import missing_mandatory_fields
        _cp=c2.execute("SELECT * FROM company WHERE id=1").fetchone()
        # « Complété » = toutes les mentions nécessaires pour facturer, pas seulement le nom.
        has_company=bool(_cp) and not missing_mandatory_fields(dict(_cp))
        has_invoices=bool(c2.execute("SELECT 1 FROM invoices LIMIT 1").fetchone() or c2.execute("SELECT 1 FROM outgoing_invoices WHERE COALESCE(status,'draft')!='draft' LIMIT 1").fetchone())
        # v475 : démarrage en 10 minutes — les étapes qui rendent Veqalio utile dès la
        # première semaine (banque, comptabilité reprise, IBAN pour le paiement, relances, veille).
        def _exists(sql):
            try:
                return bool(c2.execute(sql).fetchone())
            except Exception:
                return False
        has_bank=_exists("SELECT 1 FROM bank_transactions LIMIT 1")
        has_books=_exists("SELECT 1 FROM accounting_entries LIMIT 1")
        has_iban=bool(_cp) and bool(str((dict(_cp).get('iban') if 'iban' in _cp.keys() else '') or '').strip())
        from profitos import invoice_payment as _IP, market_watch as _MW
        from profitos.entities import current_entity_id as _cur_eid
        try:
            _collect=_IP.load(c2,_cur_eid())
            _watch=_MW.load_settings(c2,_cur_eid())
        except Exception:
            _collect,_watch={},{}
        c2.close()
        ac2=auth_cx(); team_count=ac2.execute('SELECT COUNT(*) c FROM memberships WHERE organization_id=?',(session['org_id'],)).fetchone()['c']; ac2.close()
        _org=current_org()
        _accounting=bool(_org) and feature_enabled(_org['plan'],'accounting_core')
        # v524 — Chaque étape porte sa raison d'être et son action. Sept pastilles de même
        # apparence ne disent pas par où commencer : le gabarit met en avant la première
        # non faite, avec ce qu'elle apporte et le bouton qui y mène.
        onboarding_steps=[
            {'label':'Vos informations d\'entreprise','done':has_company,'url':url_for('company'),
             'why':"Nom, adresse, SIRET, TVA : ces mentions sont obligatoires sur une facture. Sans elles, Veqalio ne peut pas en créer.",
             'action':'Renseigner mon entreprise'},
            {'label':'Vos factures en cours','done':has_invoices,'url':url_for('upload_invoices'),
             'why':"Importez vos factures existantes, ou créez-en une : Veqalio calcule alors la TVA et les écritures tout seul.",
             'action':'Importer ou créer une facture'},
            {'label':'Votre banque','done':has_bank,'url':url_for('banking'),
             'why':"Connectée ou par relevé, elle permet de rapprocher chaque encaissement de la facture correspondante.",
             'action':'Connecter ma banque'},
        ]
        if _accounting:
            onboarding_steps.append({'label':'Votre comptabilité existante','done':has_books,'url':url_for('accounting_fec_import'),
                                     'why':"Si vous teniez déjà une comptabilité, reprenez-la (fichier FEC ou à-nouveaux) pour repartir de vos vrais soldes.",
                                     'action':'Reprendre ma comptabilité'})
        if can_access('invoicing'):
            onboarding_steps.append({'label':'Votre IBAN et vos relances','done':has_iban and bool(_collect.get('auto_reminders')),'url':url_for('invoicing_collection_settings'),
                                     'why':"Votre IBAN apparaît sur vos factures, et les relances partent toutes seules quand une échéance est dépassée.",
                                     'action':'Régler mes relances'})
        if can_access('pilotage') and current_plan_is_paid():
            onboarding_steps.append({'label':'Votre secteur d\'activité','done':bool(_watch.get('sector') or _watch.get('naf')),'url':url_for('market_watch'),
                                     'why':"Il sert à repérer les appels d'offres et les tendances qui vous concernent.",
                                     'action':'Indiquer mon secteur'})
        onboarding_steps.append({'label':'Votre expert-comptable ou un collègue','done':team_count>1,'url':url_for('team'),
                                 'why':"Invitez-le : il travaille sur le même dossier, sans échange de fichiers.",
                                 'action':'Inviter quelqu\'un'})
        onboarding_next=next((s for s in onboarding_steps if not s['done']), None)
        onboarding_done=sum(1 for s in onboarding_steps if s['done'])
        # Liste de démarrage = configuration du compte : réservée aux rôles qui peuvent la mener à bien.
        show_onboarding=onboarding_done<len(onboarding_steps) and can_access('settings') and can_access('team')

        # Pouls de trésorerie : même moteur que Trésorerie & scénarios (scénario probable).
        # Affiché seulement si le plan inclut la fonctionnalité ; une erreur ici ne doit
        # jamais empêcher l'affichage du tableau de bord.
        cash_pulse=None
        org=current_org()
        if org and feature_enabled(org['plan'],'advanced_ai') and current_plan_is_paid() and can_access('pilotage'):
            try:
                from profitos.routes.cash_intelligence import build_cash_intelligence
                ci=build_cash_intelligence()
                probable=next((x for x in ci.get('curves',[]) if x['mode']=='probable'),None)
                cash_pulse={'balance':ci['cash_balance'],'as_of':ci['cash_as_of'],'stale':ci.get('balance_stale'),
                    'level':ci['alert_level'],'alert':ci['alert'],'h30':ci['horizons'][30],'h90':ci['horizons'][90],
                    'min_cash':ci['min_cash'],'min_day':ci['min_day'],
                    'svg':sparkline_svg(probable['values'],width=600,height=64,stretch=True,
                                        color={'ALERTE':'#ff6e78','VIGILANCE':'#ffc861'}.get(ci['alert_level'],'#3ddc84')) if probable else None}
            except Exception as e:
                current_app.logger.warning('Pouls de trésorerie indisponible : %s', e)
                cash_pulse=None

        # En-tête : date en toutes lettres et phrase du jour, à partir des vraies données.
        today_d=paris_today()
        jours=['lundi','mardi','mercredi','jeudi','vendredi','samedi','dimanche']
        mois=['janvier','février','mars','avril','mai','juin','juillet','août','septembre','octobre','novembre','décembre']
        today_label=f"{jours[today_d.weekday()]} {today_d.day} {mois[today_d.month-1]} {today_d.year}"
        urgent_count=sum(1 for r in top if r['type']=='RECOVER' and (r['score'] or 0)>=80)
        user=current_user() or {}
        first_name=((user.get('full_name') or '').strip().split(' ') or [''])[0]

        return render_template('dashboard.html',
            recover=recover if can_access('recover') else None,
            save=save if can_access('save') else None,
            grow=grow if can_access('grow') else None,
            pending=pending,verified=verified,top=top[:6],
            dso_svg=dso_svg if can_access('recover') else None,dso_current=dso_current,dso_delta=dso_delta,dso_period=dso_period,
            sector_benchmark=sector_benchmark if can_access('recover') else None,
            onboarding_steps=onboarding_steps,onboarding_done=onboarding_done,show_onboarding=show_onboarding,
            onboarding_next=onboarding_next,
            cash_pulse=cash_pulse,today_label=today_label,urgent_count=urgent_count,first_name=first_name)

    @app.route('/company',methods=['GET','POST'])
    @login_required
    def company():
        from profitos.company_profile import PROFILE_FIELDS, parse_company_form, save_company_profile, LEGAL_FORMS
        c=cx()
        errors=[]
        form_values=None
        if request.method=='POST':
            if not can_access('settings'):
                c.close(); flash('Seuls le propriétaire ou un administrateur peuvent modifier le profil entreprise.'); return redirect(url_for('company'))
            values,errors=parse_company_form(request.form)
            if errors:
                # Les valeurs saisies sont conservées : l'utilisateur corrige sans tout retaper.
                form_values=values
            else:
                try:
                    save_company_profile(c,values)
                except Exception:
                    c.rollback()
                    app.logger.exception('Enregistrement du profil entreprise impossible')
                    errors=["Le profil n'a pas pu être enregistré. Réessayez dans quelques instants."]
                    form_values=values
            if not errors:
                c.close()
                flash('Profil entreprise enregistré.')
                # Pas d'appel BOAMP ici (jusqu'à 20 s d'attente) : les marchés publics sont
                # actualisés par la tâche quotidienne, ou à la demande depuis Marchés publics.
                return redirect(url_for('company'))
        p=c.execute('SELECT * FROM company WHERE id=1').fetchone()
        if form_values is not None:
            merged=dict(p) if p else {}
            merged.update(form_values)
            p=merged
        from profitos.entities import current_entity_id
        settings_row=weinvoice_entity_settings(c,current_entity_id())
        from profitos import einvoice_superpdp as _es, superpdp as _sp
        superpdp_row=_es.connection(c,current_entity_id()) if _es.is_active() else None
        c.close()
        # v526 — Ce qui manque encore pour facturer, dit sur la page elle-même : sans cela,
        # on remplit, on croit avoir fini, et c'est au refus de la première facture qu'on
        # apprend qu'il manquait le SIRET ou la ville.
        from profitos.company_profile import missing_mandatory_fields
        manquants = missing_mandatory_fields(dict(p) if p else None)
        return render_template('company.html',p=p or {},weinvoice=settings_row,errors=errors,legal_forms=LEGAL_FORMS,
                               manquants=manquants,
                               weinvoice_configured=weinvoice_is_configured(),weinvoice_env=WEINVOICE_ENV,
                               einvoice_provider=_es.provider(),superpdp=superpdp_row,
                               superpdp_configured=_sp.is_configured(),
                               superpdp_company_number=_sp.company_number()), (400 if errors else 200)

    @app.route('/company/weinvoice/test',methods=['POST'])
    @login_required
    def company_weinvoice_test():
        """Lot 23.1 — teste la connexion OAuth sandbox WeInvoice/Weproc et enregistre
        le statut (jamais le secret) dans app_settings."""
        if not can_access('settings'):
            flash('Seuls le propriétaire ou un administrateur peuvent tester cette connexion.')
            return redirect(url_for('company'))
        org=current_org()
        from profitos.entities import current_entity_id
        ok,message=weinvoice_test_connection(org['id'], entity_id=current_entity_id())
        flash(('✅ ' if ok else '🔴 ') + message)
        return redirect(url_for('company'))

    @app.route('/company/weinvoice/onboard',methods=['GET','POST'])
    @login_required
    def company_weinvoice_onboard():
        """Lot 23.2 — recueille une signature réelle (nom + qualité du signataire,
        certification explicite) avant tout envoi à WeInvoice. proofRef référence
        cet enregistrement, jamais une valeur inventée."""
        if not can_access('settings'):
            flash('Seuls le propriétaire ou un administrateur peuvent lancer cet onboarding.')
            return redirect(url_for('company'))
        c=cx(); from profitos.entities import current_entity_id, resolve_entity
        eid=current_entity_id(); company_row=resolve_entity(c,eid); c.close()
        if not company_row or not company_row['name'] or not company_row['siret'] or not company_row['address']:
            flash("Nom, SIRET et adresse doivent être renseignés dans le profil entreprise avant l'onboarding WeInvoice.")
            return redirect(url_for('company'))

        if request.method=='GET':
            return render_template('weinvoice_agreement.html',company=company_row)

        signatory_name=request.form.get('signatory_name','').strip()
        signatory_quality=request.form.get('signatory_quality','').strip()
        if not request.form.get('certify'):
            flash("Vous devez certifier être habilité(e) à engager l'entreprise pour continuer.")
            return redirect(url_for('company_weinvoice_onboard'))
        if not signatory_name or not signatory_quality:
            flash('Le nom et la qualité du signataire sont requis.')
            return redirect(url_for('company_weinvoice_onboard'))

        user=current_user()
        try:
            proof_ref,signed_at,_agreement_id=weinvoice_record_agreement(
                signatory_name,signatory_quality,request.remote_addr or '',
                user_id=(user['id'] if user else None), entity_id=eid,
            )
        except ValueError as e:
            flash(str(e))
            return redirect(url_for('company_weinvoice_onboard'))

        ok,message=weinvoice_onboard_company(company_row,signatory_name,signatory_quality,proof_ref,signed_at,entity_id=eid)
        flash(('✅ ' if ok else '🔴 ') + message)
        return redirect(url_for('company'))

    @app.route('/company/weinvoice/refresh',methods=['POST'])
    @login_required
    def company_weinvoice_refresh():
        """Rafraîchit manuellement le statut d'onboarding (GET .../client-onboarding).
        Le webhook reste la méthode recommandée par WeInvoice pour le temps réel ;
        ce bouton sert de filet de sécurité si un webhook a été manqué."""
        if not can_access('settings'):
            flash('Seuls le propriétaire ou un administrateur peuvent actualiser ce statut.')
            return redirect(url_for('company'))
        c=cx(); from profitos.entities import current_entity_id
        eid=current_entity_id(); row=weinvoice_entity_settings(c,eid); c.close()
        if not row or not row['weinvoice_company_id']:
            flash("Aucun identifiant WeInvoice enregistré — lancez d'abord l'inscription à la plateforme depuis le profil entreprise.")
            return redirect(url_for('company'))
        ok,message=weinvoice_refresh_status(row['weinvoice_company_id'], entity_id=eid)
        flash(('✅ ' if ok else '🔴 ') + message)
        return redirect(url_for('company'))

    @app.route('/webhooks/weinvoice/client-onboarding',methods=['POST'])
    def weinvoice_onboarding_webhook():
        """Réception de l'événement client.onboarding.status_changed. Route publique
        (server-to-server, sans session) mais protégée par vérification de signature
        — voir weinvoice.verify_webhook_signature() et son avertissement sur
        l'hypothèse Svix à confirmer contre la vraie doc WeInvoice."""
        webhook_id=request.headers.get('webhook-id','')
        webhook_timestamp=request.headers.get('webhook-timestamp','')
        signature=request.headers.get('webhook-signature','')
        raw_body=request.get_data()
        try:
            weinvoice_verify_webhook(webhook_id,webhook_timestamp,raw_body,signature)
        except WeInvoiceWebhookError as e:
            log_ops_event('WEINVOICE_WEBHOOK_REJECTED','WARNING',detail=str(e))
            abort(401)
        payload=request.get_json(silent=True) or {}
        weinvoice_handle_webhook(payload)
        return jsonify(received=True)


    @app.route('/webhooks/weinvoice/invoice-status',methods=['POST'])
    def weinvoice_invoice_status_webhook():
        """Lot 23.4 — réception signée des événements invoice.status.* WeInvoice."""
        webhook_id=request.headers.get('webhook-id','')
        webhook_timestamp=request.headers.get('webhook-timestamp','')
        signature=request.headers.get('webhook-signature','')
        raw_body=request.get_data()
        try:
            weinvoice_verify_webhook(webhook_id,webhook_timestamp,raw_body,signature,secret_name='invoice')
        except WeInvoiceWebhookError as e:
            log_ops_event('WEINVOICE_INVOICE_WEBHOOK_REJECTED','WARNING',detail=str(e))
            abort(401)
        payload=request.get_json(silent=True) or {}
        applied=weinvoice_handle_invoice_status_webhook(payload,webhook_id=webhook_id)
        # Un événement invoice.status.* signé mais non appliqué ne doit pas être
        # acquitté en 2xx : WeInvoice considérerait alors la livraison comme
        # définitive et ne la retenterait pas. Un 503 demande une relivraison,
        # utile notamment si la facture locale n'est pas encore visible au moment
        # où le webhook arrive. Les doublons déjà traités renvoient True et restent
        # donc acquittés en 2xx grâce à l'idempotence côté weinvoice.py.
        event_name=str(payload.get('event_name') or '') if isinstance(payload,dict) else ''
        if event_name.startswith('invoice.status.') and not applied:
            log_ops_event('WEINVOICE_INVOICE_WEBHOOK_RETRY','WARNING',
                          detail=f'webhook_id={webhook_id} event={event_name}')
            return jsonify(received=True,applied=False,retry=True),503
        return jsonify(received=True,applied=bool(applied))

    @app.route('/margin-watch',methods=['GET','POST'])
    @login_required
    @requires_active_plan
    @require_area('save')
    def margin_watch():
        """Suivi manuel de l'érosion de marge sur contrats à prix fixe, par comparaison
        avec un indice de référence choisi par l'utilisateur (indice sectoriel, IPC,
        indice contractuel ou indice interne — saisi manuellement, pas d'accès API
        temps réel ici)."""
        c=cx()
        from profitos import market_watch as MW
        from profitos.entities import current_entity_id
        from profitos.routes.market_watch import _company_texts, _effective_sector
        watch_settings=MW.load_settings(c,current_entity_id())
        watch_sector,_guess=_effective_sector(watch_settings,_company_texts(c,current_entity_id()))
        watch_codes=[x for x in MW.series_for(dict(watch_settings,sector=watch_sector))
                     if MW.is_price_index(MW.definition(x,watch_settings.get('custom')))]
        settings_row=c.execute('SELECT price_index_name FROM app_settings WHERE id=1').fetchone()
        index_name=(settings_row['price_index_name'] if settings_row and settings_row['price_index_name'] else 'INDICE').strip() or 'INDICE'
        if request.method=='POST':
            form=request.form.get('form_type')
            if form=='index_name':
                veille=(request.form.get('veille_code') or '').strip()
                if veille and veille in watch_codes:
                    new_name=MW.VEILLE_PREFIX+veille
                else:
                    new_name=request.form.get('index_name','').strip()[:60] or 'INDICE'
                    if new_name.startswith(MW.VEILLE_PREFIX):
                        new_name='INDICE'
                c.execute("INSERT INTO app_settings(id,price_index_name,updated_at) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET price_index_name=excluded.price_index_name,updated_at=excluded.updated_at",(new_name,now())); c.commit()
                flash(f"Indice de référence mis à jour : {MW.index_label(new_name,watch_settings.get('custom'))}.")
                c.close(); return redirect(url_for('margin_watch'))
            if form=='reading' and index_name.startswith(MW.VEILLE_PREFIX):
                flash("Cet indice est mis à jour automatiquement par la veille : aucun relevé à saisir.")
            elif form=='reading':
                d=request.form.get('reading_date','').strip(); v=request.form.get('value','').strip()
                try: v=form_float(v) if v else None
                except ValueError: v=None
                if d and v is not None:
                    c.execute('INSERT INTO price_index_readings(index_name,reading_date,value,created_at) VALUES(?,?,?,?)',(index_name,d,v,now())); c.commit()
                    flash(f'Relevé {index_name} enregistré.')
                else:
                    flash('Date et valeur requises pour un relevé.')
            elif form=='contract':
                name=request.form.get('project_name','').strip(); customer=request.form.get('customer','').strip()
                try: amount=form_float(request.form.get('amount','0'))
                except ValueError: amount=0
                signed=request.form.get('signed_date','').strip()
                try: mat_share=form_float(request.form.get('materials_share_pct','30'))
                except ValueError: mat_share=30
                if name and amount and signed:
                    c.execute('INSERT INTO fixed_price_contracts(project_name,customer,amount,signed_date,materials_share_pct,status,created_at) VALUES(?,?,?,?,?,?,?)',
                        (name,customer,amount,signed,mat_share,'ACTIVE',now())); c.commit()
                    flash('Contrat à prix fixe ajouté au suivi.')
                else:
                    flash('Nom du projet, montant et date de signature requis.')
            c.close(); return redirect(url_for('margin_watch'))

        readings=MW.index_readings(c,index_name)
        contracts=c.execute("SELECT * FROM fixed_price_contracts WHERE status='ACTIVE' ORDER BY signed_date DESC").fetchall()
        c.close()

        alerts=[]
        if readings:
            latest=readings[-1]
            for ct in contracts:
                # Indice le plus proche de la date de signature (le dernier relevé <= date signée,
                # sinon le premier relevé disponible si tous sont postérieurs).
                baseline=None
                for r in readings:
                    if r['reading_date']<=ct['signed_date']: baseline=r
                if baseline is None: baseline=readings[0]
                if baseline['value'] and latest['value'] and baseline['id']!=latest['id']:
                    change_pct=(latest['value']-baseline['value'])/baseline['value']*100
                    at_risk=ct['amount']*(ct['materials_share_pct']/100)*(change_pct/100)
                    alerts.append({'contract':ct,'baseline':baseline,'latest':latest,
                        'change_pct':round(change_pct,1),'at_risk':round(at_risk),
                        'is_erosion':change_pct>0})
        alerts.sort(key=lambda a:abs(a['at_risk']),reverse=True)

        return render_template('margin_watch.html',readings=readings,contracts=contracts,alerts=alerts,index_name=index_name,
                               index_label=MW.index_label(index_name,watch_settings.get('custom')),
                               auto_index=index_name.startswith(MW.VEILLE_PREFIX),
                               watch_options=[(x,MW.definition(x,watch_settings.get('custom'))['label']) for x in watch_codes])

    @app.route('/portfolio')
    @login_required
    def portfolio():
        """Vue consolidée de toutes les organisations de l'utilisateur — utile pour un
        cabinet comptable qui gère plusieurs clients depuis un seul compte."""
        from profitos.routes.cabinet import cabinet_organizations
        orgs=cabinet_organizations()  # rôle propriétaire/admin/comptable dans CHAQUE organisation listée
        rows=[]
        for org in orgs:
            try:
                tc=tenant_cx_direct(org['id'])
                from profitos.receivables import open_receivables
                recover=sum(r['outstanding'] for r in open_receivables(tc) if r['overdue'])
                save=tc.execute("SELECT COALESCE(SUM(value),0) t FROM opportunities WHERE type='SAVE' AND status='OPEN'").fetchone()['t']
                grow_n=tc.execute("SELECT COUNT(*) c FROM opportunities WHERE type='GROW' AND status='OPEN'").fetchone()['c']
                pending=tc.execute("SELECT COUNT(*) c FROM actions WHERE status='PENDING'").fetchone()['c']
                tc.close()
                rows.append({'org':org,'recover':recover,'save':save,'grow':grow_n,'pending':pending,'error':None})
            except Exception as e:
                current_app.logger.warning('Portfolio tenant unavailable org_id=%s: %s', org['id'], type(e).__name__)
                rows.append({'org':org,'recover':0,'save':0,'grow':0,'pending':0,'error':'Données momentanément indisponibles.'})
        totals={'recover':sum(r['recover'] for r in rows),'save':sum(r['save'] for r in rows),
                'grow':sum(r['grow'] for r in rows),'pending':sum(r['pending'] for r in rows)}
        return render_template('portfolio.html',rows=rows,totals=totals)

    @app.route('/partners',methods=['GET','POST'])
    @login_required
    @requires_active_plan
    @require_area('grow')
    def partners():
        """Radar de partenaires : répertoire partagé opt-in entre organisations Veqalio.
        Aucune donnée n'est visible pour les autres tant que l'organisation n'a pas activé
        explicitement le partage — action volontaire, jamais activée par défaut."""
        org=current_org(); ac=auth_cx()
        if request.method=='POST':
            action=request.form.get('action')
            if action=='opt_in':
                if current_role() not in ('OWNER','ADMIN'):
                    ac.close(); flash("Seuls le propriétaire ou un administrateur peuvent activer le partage."); return redirect(url_for('partners'))
                c=cx(); comp=c.execute('SELECT * FROM company WHERE id=1').fetchone(); c.close()
                if not comp or not comp['name']:
                    ac.close(); flash("Complétez d'abord votre profil entreprise avant d'activer le partage."); return redirect(url_for('company'))
                contact=request.form.get('contact_email','').strip() or current_user()['email']
                ac.execute('''INSERT INTO partner_directory(organization_id,company_name,department,activities,contact_email,opted_in,updated_at)
                              VALUES(?,?,?,?,?,1,?)
                              ON CONFLICT(organization_id) DO UPDATE SET company_name=excluded.company_name,
                                department=excluded.department,activities=excluded.activities,
                                contact_email=excluded.contact_email,opted_in=1,updated_at=excluded.updated_at''',
                    (org['id'],comp['name'],comp['department'],comp['activities'],contact,now())); ac.commit()
                log_activity('PARTNER_DIRECTORY_OPT_IN','Profil rendu visible pour le radar de partenaires')
                flash('Votre profil est maintenant visible par les autres organisations Veqalio dans le radar de partenaires.')
            elif action=='opt_out':
                ac.execute('UPDATE partner_directory SET opted_in=0,updated_at=? WHERE organization_id=?',(now(),org['id'])); ac.commit()
                log_activity('PARTNER_DIRECTORY_OPT_OUT','Profil retiré du radar de partenaires')
                flash('Votre profil a été retiré du radar de partenaires.')
            ac.close(); return redirect(url_for('partners'))

        my_entry=ac.execute('SELECT * FROM partner_directory WHERE organization_id=?',(org['id'],)).fetchone()
        matches=[]
        if my_entry and my_entry['opted_in']:
            my_terms=set(profile_terms({'activities':my_entry['activities']}))
            others=ac.execute('SELECT * FROM partner_directory WHERE opted_in=1 AND organization_id!=?',(org['id'],)).fetchall()
            for o in others:
                other_terms=set(profile_terms({'activities':o['activities']}))
                same_dept=bool(my_entry['department']) and my_entry['department']==o['department']
                complementary=bool(my_terms) and bool(other_terms) and not (my_terms & other_terms)
                if complementary:
                    matches.append({'org':o,'same_dept':same_dept})
            matches.sort(key=lambda m:not m['same_dept'])
        ac.close()
        return render_template('partners.html',my_entry=my_entry,matches=matches)

    @app.route('/pay-status/<token>')
    def public_invoice_status(token):
        """Portail client public — aucune authentification requise. N'expose QUE le strict
        nécessaire pour une facture précise (montant, statut, échéance), jamais le reste
        des données de l'organisation. Le token est non-devinable (20 octets aléatoires)."""
        mapping=resolve_public_invoice_token(token)
        if not mapping:
            abort(404)
        tc=tenant_cx_direct(mapping['organization_id'])
        inv=tc.execute('SELECT *,MAX(amount-paid_amount,0) outstanding FROM invoices WHERE id=? AND public_token=?',(mapping['invoice_local_id'],token)).fetchone()
        tc.close()
        if not inv:
            abort(404)
        ac=auth_cx(); org=ac.execute('SELECT name FROM organizations WHERE id=?',(mapping['organization_id'],)).fetchone(); ac.close()
        return render_template('pay_status.html',inv=inv,org_name=org['name'] if org else '')

    @app.route('/export-download/<token>')
    def export_download(token):
        """Téléchargement public authentifié par token — utilisé par le lien envoyé au
        comptable. Régénère l'export RECOVER à la demande (jamais de fichier stocké)."""
        ac=auth_cx()
        mapping=ac.execute('SELECT * FROM export_tokens WHERE token=?',(token_digest(token),)).fetchone()
        org_row=ac.execute('SELECT * FROM organizations WHERE id=?',(mapping['organization_id'],)).fetchone() if mapping else None
        ac.close()
        if not mapping or not org_row or not org_has_access(org_row):
            abort(404)
        created=parse_dt(mapping['created_at'])
        if not created or datetime.now(timezone.utc)-created>timedelta(days=7):
            abort(410, description="Ce lien d'export a expiré. Demandez un nouvel envoi à l'entreprise.")
        tc=tenant_cx_direct(mapping['organization_id'])
        from profitos.receivables import open_receivables
        try:
            rows=sorted((r for r in open_receivables(tc) if r['overdue']),key=lambda r:r['score'],reverse=True)
        finally:
            tc.close()
        data=[{'Client':r['customer'],'N° facture':r['invoice_number'],'Origine':r['source_label'],'Type':'Retenue contractuelle' if r['kind']=='RETENTION' else 'Facture',
               'Montant dû (€)':round(r['outstanding'],2),'Jours de retard':r['days_overdue'],
               "Date d'échéance":fr_date(r['due_date']),'Score':r['score']} for r in rows]
        return export_response(data,'profitos-recover')

    @app.route('/profit-audit',methods=['GET','POST'])
    def public_profit_audit():
        """Calculateur public sans compte — aimant à leads. Estimation indicative
        basée sur des heuristiques générales, pas sur de vraies données client
        (le visiteur n'a encore rien uploadé)."""
        result=None
        if request.method=='POST':
            try:
                revenue=form_float(request.form.get('revenue','0'))
                overdue_invoices=int(request.form.get('overdue_invoices','0'))
            except ValueError:
                revenue=0; overdue_invoices=0
            revenue=max(0,min(revenue,50_000_000))
            overdue_invoices=max(0,min(overdue_invoices,200))
            # Heuristique indicative : ~1,5% du CA annuel est généralement en créances
            # en retard, ajusté par le nombre de factures en retard déclaré.
            base_recoverable=revenue*0.015
            adjustment=1+min(overdue_invoices,20)*0.05
            recoverable_low=round(base_recoverable*adjustment*0.6,-2)
            recoverable_high=round(base_recoverable*adjustment*1.4,-2)
            savings_estimate=round(revenue*0.004,-2)
            result={'recoverable_low':recoverable_low,'recoverable_high':recoverable_high,'savings_estimate':savings_estimate}
        return render_template('profit_audit_public.html',result=result)

    @app.route('/demo',methods=['GET','POST'])
    @rate_limit(5,3600)
    def request_demo():
        """Demande de démo publique — aucune authentification requise."""
        if request.method=='POST':
            # Champ piège invisible : un robot le remplit, un humain non.
            if (request.form.get('website') or '').strip():
                return render_template('demo_thanks.html',contact_email=os.environ.get('DEMO_REPLY_EMAIL','contact@veqalio.com'))
            def field(name,limit):
                return re.sub(r'[\r\n<>]',' ',request.form.get(name,'')).strip()[:limit]
            full_name=field('full_name',80)
            company=field('company',120)
            email=request.form.get('email','').strip()[:160]
            phone=field('phone',30)
            sector=field('sector',80)
            company_size=field('company_size',40)
            primary_need=field('primary_need',120)
            message=request.form.get('message','').strip()[:2000]
            # SIREN (ou SIRET) obligatoire et contrôlé (clé de Luhn) : écarte les demandes
            # fantaisistes et permet de vérifier l'entreprise avant de rappeler.
            siren_raw=re.sub(r'[\s.\-]','',request.form.get('siren',''))[:20]
            siren=siren_raw[:9] if re.fullmatch(r'\d{9}|\d{14}',siren_raw) else ''

            def form_error(msg):
                flash(msg)
                return render_template('demo_request.html',form=request.form),400
            if not (full_name and company and email and siren_raw and sector and primary_need):
                return form_error('Nom, entreprise, SIREN, e-mail, secteur et besoin principal sont requis.')
            from profitos.legal import siren_valid
            if not siren or not siren_valid(siren):
                return form_error("SIREN invalide : indiquez les 9 chiffres de votre SIREN (ou les 14 de votre SIRET), "
                                  "tels qu'ils figurent sur votre extrait Kbis ou sur annuaire-entreprises.data.gouv.fr.")
            if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',email):
                return form_error("Adresse e-mail invalide.")
            ac=auth_cx()
            ac.execute('INSERT INTO demo_requests(full_name,company,siren,email,phone,sector,company_size,primary_need,message,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (full_name,company,siren,email,phone,sector,company_size,primary_need,message,'NOUVEAU',now())); ac.commit(); ac.close()
            admin_email=os.environ.get('DEMO_NOTIFY_EMAIL','').strip()
            reply_email=os.environ.get('DEMO_REPLY_EMAIL','contact@veqalio.com').strip() or 'contact@veqalio.com'

            # 1) Notification commerciale complète vers l'administrateur.
            if admin_email:
                admin_html=render_template('email_demo_admin.html',full_name=full_name,company=company,siren=siren,
                    email=email,phone=phone,sector=sector,company_size=company_size,
                    primary_need=primary_need,message=message)
                send_email(admin_email,f'Demande de démo — {company}',admin_html,reply_to=email)

            # 2) Accusé de réception immédiat au prospect. Le Reply-To pointe vers
            # une adresse humaine afin qu'une réponse ne parte jamais vers noreply@.
            confirmation_html=render_template('email_demo_confirmation.html',full_name=full_name,
                company=company,reply_email=reply_email)
            if check_recipient_rate('demo_ack',email): send_email(email,'Votre demande de démonstration Veqalio',confirmation_html,reply_to=reply_email,kind='system')

            return render_template('demo_thanks.html',contact_email=reply_email)
        return render_template('demo_request.html',form={})

    @app.route('/admin/demo-requests',methods=['GET'])
    @login_required
    def demo_requests_admin():
        ac=auth_cx()
        # Adresse vérifiée exigée : sinon n'importe qui pourrait s'inscrire avec l'adresse
        # d'administration (si elle n'a pas encore de compte) et lire les demandes de démo.
        user=ac.execute('SELECT email FROM users WHERE id=? AND email_verified=1',(session.get('user_id'),)).fetchone()
        admin_email=os.environ.get('DEMO_NOTIFY_EMAIL','').strip().lower()
        if not user or not admin_email or (user['email'] or '').strip().lower()!=admin_email:
            ac.close(); abort(403)
        rows=ac.execute('SELECT * FROM demo_requests ORDER BY created_at DESC').fetchall(); ac.close()
        return render_template('demo_requests_admin.html',demo_requests=rows)

    @app.route('/admin/demo-requests/<int:request_id>/status',methods=['POST'])
    @login_required
    def demo_request_status(request_id):
        ac=auth_cx()
        # Adresse vérifiée exigée : sinon n'importe qui pourrait s'inscrire avec l'adresse
        # d'administration (si elle n'a pas encore de compte) et lire les demandes de démo.
        user=ac.execute('SELECT email FROM users WHERE id=? AND email_verified=1',(session.get('user_id'),)).fetchone()
        admin_email=os.environ.get('DEMO_NOTIFY_EMAIL','').strip().lower()
        if not user or not admin_email or (user['email'] or '').strip().lower()!=admin_email:
            ac.close(); abort(403)
        status=request.form.get('status','NOUVEAU').upper()
        allowed={'NOUVEAU','CONTACTE','DEMO_PLANIFIEE','CONVERTI','PERDU'}
        if status not in allowed: status='NOUVEAU'
        ac.execute('UPDATE demo_requests SET status=? WHERE id=?',(status,request_id)); ac.commit(); ac.close()
        flash('Statut de la demande mis à jour.')
        return redirect(url_for('demo_requests_admin'))

    @app.route('/pricing')
    def pricing():
        """Page tarifs publique — aucune authentification requise."""
        period='year' if (request.args.get('periode') or '').lower()=='annuel' else 'month'
        return render_template('pricing.html',plans=STRIPE_PLANS,plan_limits=PLAN_LIMITS,annual_ok=annual_billing_available(),period=period)

    @app.route('/fonctionnalites')
    def features_overview():
        """Page publique listant toutes les fonctionnalités, organisées par catégorie.
        Aucune authentification requise — reflète uniquement des fonctionnalités
        réellement construites, pas une roadmap ou des intentions."""
        categories=[
            {'icon':'💶','color':'red','title':'Recouvrement','features':[
                {'name':'Créances impayées priorisées','desc':"Score de risque calculé sur montant, retard et historique — pour savoir quoi relancer en premier."},
                {'name':'Retenues contractuelles','desc':"Suivi des montants retenus et de leur date de libération, avec relance dédiée."},
                {'name':'Simulateur de caution','desc':"Estime le coût de remplacer une retenue en numéraire par une caution bancaire."},
                {'name':'Rapprochement bancaire','desc':"Importez un relevé bancaire : Veqalio propose les correspondances avec les factures ouvertes."},
                {'name':'Relances e-mail et SMS','desc':"Rédigées automatiquement, jamais envoyées sans votre validation explicite."},
                {'name':'Portail client public','desc':"Lien sécurisé permettant à un client de consulter le statut de sa facture, sans compte."},
            ]},
            {'icon':'📉','color':'gold','title':'Économies & marge','features':[
                {'name':'Doublons de dépenses','desc':"Détecte les paiements en double au même fournisseur."},
                {'name':'Hausses fournisseurs','desc':"Repère les augmentations de prix inhabituelles d'un mois sur l'autre."},
                {'name':'Contrats dormants','desc':"Identifie les abonnements ou contrats payés sans activité récente."},
                {'name':'Suivi des marges','desc':"Suit l'érosion de marge sur vos contrats à prix fixe, avec l'indice de référence de votre choix."},
            ]},
            {'icon':'📈','color':'green','title':'Développement commercial','features':[
                {'name':'Opportunités de marché','desc':"Appels d'offres publics (BOAMP) correspondant à votre profil d'activité."},
                {'name':'Radar de partenaires','desc':"Trouvez des entreprises complémentaires pour répondre ensemble à un marché."},
                {'name':'Filtres avancés','desc':"Recherche par score, montant ou mot-clé sur toutes vos opportunités."},
            ]},
            {'icon':'🧠','color':'blue','title':'Trésorerie & décisions','features':[
                {'name':'Prévision de trésorerie','desc':"Projection à 30/60/90 jours à partir de votre solde, de vos factures clients et fournisseurs restant dues et de vos dépenses datées, avec trois scénarios."},
                {'name':'Simulateur de décision','desc':"Compare un scénario avant/après optimisation, avec les hypothèses toujours visibles."},
                {'name':'Diagnostic financier','desc':"Score de maîtrise financière détaillé composante par composante, calculé par des règles d'analyse explicites."},
                {'name':'Garde-fou de cohérence','desc':"N'invente jamais un revenu ou une charge non déclarée dans les recommandations."},
            ]},
            {'icon':'📅','color':'purple','title':'Pilotage & reporting','features':[
                {'name':'Calendrier unifié','desc':"Échéances de factures, retenues et deadlines d'appels d'offres, en un seul endroit."},
                {'name':'Rapport hebdomadaire','desc':"Résumé des nouveautés de la semaine (créances, économies, marchés publics) envoyé automatiquement chaque lundi matin (désactivable dans Paramètres)."},
                {'name':'Rapport mensuel PDF','desc':"Document téléchargeable pour un comité de direction ou une banque."},
                {'name':'Export vers votre comptable','desc':"Lien de téléchargement sécurisé, envoyé automatiquement chaque lundi si l'option est activée dans Paramètres."},
                {'name':'Journal d\'audit','desc':"Trace exportable de chaque action et changement de statut, utile en cas de contrôle."},
                {'name':'Performance d\'équipe','desc':"Nombre d'actions traitées par personne, pour objectiver la charge de travail."},
                {'name':'Benchmark des délais de paiement','desc':"Facultatif et désactivé par défaut : si vous l'activez dans Paramètres, votre retard moyen (seul chiffre partagé, anonymisé) est comparé à celui des autres organisations volontaires, à partir de 5."},
            ]},
            {'icon':'👥','color':'teal','title':'Organisation & équipe','features':[
                {'name':'Rôles par personne','desc':"Propriétaire, administrateur, comptable, commercial — chacun ne voit que ce qui le concerne."},
                {'name':'Multi-organisation','desc':"Un cabinet comptable gère plusieurs clients depuis un seul compte, avec vue consolidée."},
                {'name':'Programme de parrainage','desc':"Un mois offert quand une organisation que vous parrainez devient cliente."},
            ]},
            {'icon':'🔒','color':'red','title':'Sécurité & confiance','features':[
                {'name':'Export de vos données','desc':"Téléchargement complet de vos données à tout moment, conforme RGPD."},
                {'name':'Suppression de compte','desc':"Effacement définitif possible, avec confirmation explicite avant toute suppression."},
                {'name':'Validation humaine partout','desc':"Aucune relance, aucun envoi, aucune action sensible sans votre approbation."},
                {'name':'Isolation stricte des données','desc':"Chaque organisation est cloisonnée : aucune donnée financière n'est partagée entre elles, sauf votre retard moyen de paiement si vous activez vous-même le benchmark anonymisé."},
            ]},
            {'icon':'🔗','color':'blue','title':'Intégrations & accès','features':[
                {'name':'API en lecture seule','desc':"Connectez vos propres outils à vos données Veqalio."},
                {'name':'Application installable','desc':"Ajoutez Veqalio à votre écran d'accueil, comme une vraie application."},
                {'name':'Marque personnalisée','desc':"Logo et couleur d'accent adaptables à votre identité visuelle, sur les plans concernés."},
                {'name':'Thème clair ou sombre','desc':"Au choix, selon votre préférence."},
            ]},
        ]
        return render_template('features_overview.html',categories=categories)

    @app.route('/customer-tags/set',methods=['POST'])
    @login_required
    @requires_active_plan
    @require_area('recover')
    def customer_tag_set():
        """Étiquette un client (VIP/RISQUE/FIABLE) — affichée sur RECOVER pour aider
        à prioriser visuellement, sans impacter les calculs de score existants."""
        customer=request.form.get('customer','').strip()
        tag=request.form.get('tag','').strip().upper()
        note=request.form.get('note','').strip()
        if not customer:
            flash('Client requis.'); return redirect(request.referrer or url_for('recover'))
        if tag not in ('VIP','RISQUE','FIABLE','',None):
            tag=''
        c=cx()
        if tag:
            c.execute('''INSERT INTO customer_tags(customer_name_norm,customer_name_display,tag,note,updated_at)
                         VALUES(?,?,?,?,?)
                         ON CONFLICT(customer_name_norm) DO UPDATE SET
                           customer_name_display=excluded.customer_name_display,tag=excluded.tag,
                           note=excluded.note,updated_at=excluded.updated_at''',
                (norm(customer),customer,tag,note,now()))
        else:
            c.execute('DELETE FROM customer_tags WHERE customer_name_norm=?',(norm(customer),))
        c.commit(); c.close()
        flash(f"Étiquette mise à jour pour {customer}." if tag else f"Étiquette retirée pour {customer}.")
        return redirect(request.referrer or url_for('recover'))

    @app.route('/calendar')
    @login_required
    @requires_active_plan
    @require_area('recover')
    def calendar_view():
        """Vue unifiée des échéances : factures en retard, retenues contractuelles
        libérables, deadlines GROW — tout au même endroit, triées par date."""
        c=cx()
        events=[]
        # Échéances clients : factures émises ET importées (vue unique des créances).
        from profitos.receivables import open_receivables, detail_url
        from profitos.entities import current_entity_id
        for r in open_receivables(c,current_entity_id()):
            if r['kind']=='RETENTION':
                if r['retention_release_date']:
                    events.append({'date':r['retention_release_date'],'type':'RETENTION','label':f"Retenue libérable — {r['customer']} (#{r['invoice_number']})",'value':r['outstanding'],'detail_kind':'RECOVER','item_id':r['id'],'url':detail_url(r)})
            elif r['due_date']:
                events.append({'date':r['due_date'],'type':'RECOVER','label':f"Facture #{r['invoice_number']} — {r['customer']}",'value':r['outstanding'],'detail_kind':'RECOVER','item_id':r['id'],'url':detail_url(r),'source_label':r['source_label']})
        if can_access('grow'):
            for r in c.execute("SELECT id,title,buyer,deadline FROM opportunities WHERE type='GROW' AND status='OPEN' AND deadline IS NOT NULL").fetchall():
                events.append({'date':r['deadline'],'type':'GROW','label':f"{r['title']} — {r['buyer'] or ''}",'value':0,'detail_kind':'GROW','item_id':r['id']})
        c.close()
        events.sort(key=lambda e:e['date'] or '')
        today_iso=paris_today().isoformat()
        past=[e for e in events if e['date']<today_iso]
        upcoming=[e for e in events if e['date']>=today_iso]
        return render_template('calendar.html',upcoming=upcoming,past_count=len(past))


    def _recover_filtered_rows():
        """Applique les filtres/recherche de la query string RECOVER (filter, q, min_amount,
        max_amount, date_from, date_to). Partagé entre l'écran RECOVER et son export."""
        # Vue unique : factures émises dans Veqalio + factures importées.
        from profitos.receivables import open_receivables
        c=cx()
        try:
            all_open=open_receivables(c,current=True)
        finally:
            c.close()
        active=sorted((r for r in all_open if r['overdue']),key=lambda r:r['score'],reverse=True)
        total=sum(x['outstanding'] for x in active)
        filt=request.args.get('filter','all')
        if filt=='overdue':
            rows=[r for r in active if r['kind']!='RETENTION']
        elif filt=='retention':
            rows=sorted((r for r in all_open if r['kind']=='RETENTION'),key=lambda r:r['retention_release_date'] or r['due_date'] or '')
        else:
            rows=active
        q=request.args.get('q','').strip()
        min_amount=request.args.get('min_amount','').strip()
        max_amount=request.args.get('max_amount','').strip()
        date_from=request.args.get('date_from','').strip()
        date_to=request.args.get('date_to','').strip()
        if q:
            qn=norm(q)
            rows=[r for r in rows if qn in norm(r['customer']) or qn in norm(r['invoice_number'])]
        if min_amount:
            try: mn=float(min_amount); rows=[r for r in rows if r['outstanding']>=mn]
            except ValueError: pass
        if max_amount:
            try: mx=float(max_amount); rows=[r for r in rows if r['outstanding']<=mx]
            except ValueError: pass
        if date_from:
            rows=[r for r in rows if r['due_date'] and r['due_date']>=date_from]
        if date_to:
            rows=[r for r in rows if r['due_date'] and r['due_date']<=date_to]
        return rows,total,filt,q,min_amount,max_amount,date_from,date_to

    @app.route('/recover')
    @login_required
    @requires_active_plan
    @require_area('recover')
    def recover():
        rows,total,filt,q,min_amount,max_amount,date_from,date_to=_recover_filtered_rows()
        c=cx(); tags=c.execute('SELECT * FROM customer_tags').fetchall(); c.close()
        tags_map={t['customer_name_norm']:t['tag'] for t in tags}
        for r in rows: r['customer_tag']=tags_map.get(norm(r['customer']))
        return render_template('recover.html',rows=rows,total=total,filt=filt,today=paris_today().isoformat(),
            q=q,min_amount=min_amount,max_amount=max_amount,date_from=date_from,date_to=date_to)

    @app.route('/recover/export')
    @login_required
    @requires_active_plan
    @requires_paid_plan
    @require_area('recover')
    def recover_export():
        org=current_org()
        quota=quota_state('reports_per_month',organization_id=org['id'],plan=org['plan'])
        if not quota['allowed']:
            flash(f"Quota mensuel d'exports atteint pour la formule {org['plan']} ({quota['used']}/{quota['limit']}). Passez à une formule supérieure.")
            return redirect(url_for('recover'))
        rows,total,filt,q,min_amount,max_amount,date_from,date_to=_recover_filtered_rows()
        data=[{'Client':r['customer'],'N° facture':r['invoice_number'],'Origine':r['source_label'],'Type':'Retenue contractuelle' if r['kind']=='RETENTION' else 'Facture',
               'Montant dû (€)':round(r['outstanding'],2),'Jours de retard':r['days_overdue'],
               "Date d'échéance":fr_date(r['due_date']),'Score':r['score']} for r in rows]
        record_usage('reports_per_month',organization_id=org['id'])
        return export_response(data,'profitos-recover')

    def _filter_rows(rows,q,min_value,max_value,fields,numeric_field='value'):
        """Filtre générique texte + min/max sur un champ numérique, réutilisé par SAVE et GROW."""
        if q:
            qn=norm(q); rows=[r for r in rows if any(qn in norm(r[f] or '') for f in fields)]
        if min_value:
            try: mn=float(min_value); rows=[r for r in rows if (r[numeric_field] or 0)>=mn]
            except (ValueError,KeyError): pass
        if max_value:
            try: mx=float(max_value); rows=[r for r in rows if (r[numeric_field] or 0)<=mx]
            except (ValueError,KeyError): pass
        return rows

    @app.route('/save')
    @login_required
    @requires_active_plan
    @require_area('save')
    def save():
        from profitos.entities import current_entity_id
        eid=current_entity_id()
        entity_filter='entity_id=?' if eid else 'entity_id IS NULL'
        entity_params=(eid,) if eid else ()
        c=cx(); rows=c.execute(f"SELECT * FROM opportunities WHERE type='SAVE' AND status='OPEN' AND {entity_filter} ORDER BY score DESC",entity_params).fetchall(); c.close()
        total=sum(x['value'] for x in rows)
        from profitos.routes.money_hunter import split_save_totals, save_nature_label, reliability_label, SAVE_NATURES, save_nature
        one_off,annual=split_save_totals(rows)
        q=request.args.get('q','').strip(); min_value=request.args.get('min_value','').strip(); max_value=request.args.get('max_value','').strip()
        rows=[dict(r) for r in _filter_rows(rows,q,min_value,max_value,['title','details'])]
        for r in rows:
            r['nature_label']=save_nature_label(r['title'])
            r['reliability']=reliability_label(r['score'])
            r['rule']=SAVE_NATURES.get(save_nature(r['title']),{}).get('rule',"règle d'analyse des dépenses")
        return render_template('save.html',rows=rows,total=total,one_off=one_off,annual=annual,q=q,min_value=min_value,max_value=max_value)

    @app.route('/save/export')
    @login_required
    @requires_active_plan
    @requires_paid_plan
    @require_area('save')
    def save_export():
        org=current_org()
        quota=quota_state('reports_per_month',organization_id=org['id'],plan=org['plan'])
        if not quota['allowed']:
            flash(f"Quota mensuel d'exports atteint pour la formule {org['plan']} ({quota['used']}/{quota['limit']}). Passez à une formule supérieure.")
            return redirect(url_for('save'))
        c=cx(); from profitos.entities import current_entity_id; eid=current_entity_id()
        ef='entity_id=?' if eid else 'entity_id IS NULL'; ep=(eid,) if eid else ()
        rows=c.execute(f"SELECT * FROM opportunities WHERE type='SAVE' AND status='OPEN' AND {ef} ORDER BY score DESC",ep).fetchall(); c.close()
        from profitos.routes.money_hunter import save_nature_label, reliability_label
        data=[{'Titre':r['title'],'Montant estimé (€)':round(r['value'],2),'Nature du montant':save_nature_label(r['title']),
               'Fiabilité':reliability_label(r['score']),'Détails':r['details']} for r in rows]
        record_usage('reports_per_month',organization_id=org['id'])
        return export_response(data,'profitos-save')

    @app.route('/grow')
    @login_required
    @requires_active_plan
    @requires_paid_plan
    @require_area('grow')
    def grow():
        p=profile()
        if not p:return render_template('grow.html',rows=[],needs_profile=True,last=None,jlist=jlist,fmt_deadline=fmt_deadline,days_left=days_left,q='',min_value='',max_value='')
        c=cx(); rows=c.execute("SELECT * FROM opportunities WHERE type='GROW' AND status='OPEN' ORDER BY score DESC").fetchall(); last=c.execute("SELECT * FROM audit_runs WHERE run_type='GROW' ORDER BY id DESC LIMIT 1").fetchone(); c.close()
        q=request.args.get('q','').strip(); min_value=request.args.get('min_value','').strip(); max_value=request.args.get('max_value','').strip()
        rows=_filter_rows(rows,q,min_value,max_value,['title','buyer'],numeric_field='score')
        return render_template('grow.html',rows=rows,needs_profile=False,last=last,jlist=jlist,fmt_deadline=fmt_deadline,days_left=days_left,q=q,min_value=min_value,max_value=max_value)

    @app.route('/grow/export')
    @login_required
    @requires_active_plan
    @requires_paid_plan
    @require_area('grow')
    def grow_export():
        org=current_org()
        quota=quota_state('reports_per_month',organization_id=org['id'],plan=org['plan'])
        if not quota['allowed']:
            flash(f"Quota mensuel d'exports atteint pour la formule {org['plan']} ({quota['used']}/{quota['limit']}). Passez à une formule supérieure.")
            return redirect(url_for('grow'))
        c=cx(); rows=c.execute("SELECT * FROM opportunities WHERE type='GROW' AND status='OPEN' ORDER BY score DESC").fetchall(); c.close()
        data=[{'Titre':r['title'],'Acheteur':r['buyer'],'Score':r['score'],
               'Départements':r['departments'],'Échéance':r['deadline'],'Source':r['source']} for r in rows]
        record_usage('reports_per_month',organization_id=org['id'])
        return export_response(data,'profitos-grow')

    @app.route('/grow/refresh',methods=['POST'])
    @login_required
    @requires_paid_plan
    @require_area('grow')
    @requires_feature('advanced_features')
    @rate_limit(6,300)
    def grow_refresh():
        try:flash(f'BOAMP actualisé : {sync_grow()} opportunités pertinentes.')
        except Exception as e:flash(f'Impossible d’actualiser BOAMP : {e}')
        return redirect(url_for('grow'))

    @app.route('/opportunity/<kind>/<int:item_id>')
    @login_required
    @requires_active_plan
    def detail(kind,item_id):
        kind=kind.upper()
        if kind=='GROW' and not current_plan_is_paid():
            return _deny_paid_feature('grow')
        if not can_access(KIND_TO_AREA.get(kind,'')):
            flash("Votre rôle ne donne pas accès à cette section."); return redirect(url_for('home'))
        from profitos.entities import current_entity_id
        c=cx(); eid=current_entity_id()
        if kind=='RECOVER':
            r=c.execute('SELECT *,MAX(amount-paid_amount,0) outstanding FROM invoices WHERE id=? AND entity_id IS ?',(item_id,eid)).fetchone()
            if not r:abort(404)
            if r['kind']=='RETENTION':
                release=r['retention_release_date']
                if release and release<=paris_today().isoformat():
                    reasons=[f"Retenue contractuelle libérable depuis le {fr_date(release)}",'contactez le client pour en demander la levée']
                elif release:
                    reasons=[f"Retenue contractuelle libérable le {fr_date(release)}",'pas encore actionnable — visible pour anticipation']
                else:
                    reasons=['Retenue contractuelle sans date de libération connue — à clarifier avec le contrat']
                o=dict(r); o.update(kind='RECOVER',title=f"Retenue contractuelle — Facture #{r['invoice_number']}",value=r['outstanding'],reasons=reasons,warnings=['la retenue contractuelle suit un régime différent d\'une facture standard'])
                # Simulateur de caution : remplacer la retenue en numéraire par une caution
                # bancaire libère la trésorerie immédiatement, contre un coût annuel en %.
                try: bond_rate=form_float(request.args.get('bond_rate','1.0'))
                except ValueError: bond_rate=1.0
                bond_rate=max(0.1,min(bond_rate,10.0))
                days_to_release=None
                if release:
                    try: days_to_release=max(0,(datetime.strptime(release,'%Y-%m-%d').date()-paris_today()).days)
                    except ValueError: pass
                bond_cost=None
                if days_to_release is not None:
                    bond_cost=r['outstanding']*(bond_rate/100)*(days_to_release/365)
                o['bond_rate']=bond_rate; o['bond_cost']=bond_cost; o['days_to_release']=days_to_release
            else:
                o=dict(r); o.update(kind='RECOVER',title=f"Facture #{r['invoice_number']}",value=r['outstanding'],reasons=[f"{r['days_overdue']} jours de retard",'montant calculé depuis les données importées'],warnings=[])
            try:
                o['buyer_risk']=buyer_risk_lookup(r['customer'],session['org_id'])
            except Exception:
                o['buyer_risk']=None
            tag_row=c.execute('SELECT tag,note FROM customer_tags WHERE customer_name_norm=?',(norm(r['customer']),)).fetchone()
            o['customer_tag']=tag_row['tag'] if tag_row else None
            o['customer_tag_note']=tag_row['note'] if tag_row else ''
        else:
            r=c.execute('SELECT * FROM opportunities WHERE id=? AND type=? AND entity_id IS ?',(item_id,kind,eid)).fetchone()
            if not r:abort(404)
            o=dict(r); o.update(kind=kind,reasons=json.loads(r['reasons'] or '[]'),warnings=json.loads(r['warnings'] or '[]'),departments=jlist(r['departments']),deadline_human=fmt_deadline(r['deadline']),days_remaining=days_left(r['deadline']))
        acts=c.execute('SELECT * FROM actions WHERE opportunity_id=? AND kind=? AND entity_id IS ? ORDER BY id DESC',(item_id,kind,eid)).fetchall()
        org=current_org()
        can_use_advanced=bool(org and feature_enabled(org['plan'],'advanced_features'))
        dce=c.execute('SELECT * FROM dce_documents WHERE opportunity_id=? ORDER BY id DESC',(item_id,)).fetchall() if kind=='GROW' and can_use_advanced else []
        history=c.execute('SELECT * FROM status_history WHERE kind=? AND entity_id=? ORDER BY id DESC',(kind,item_id)).fetchall()
        c.close(); dce_items=[]
        for d in dce:
            x=dict(d); x['analysis']=json.loads(d['analysis_json'] or '{}'); dce_items.append(x)
        return render_template('detail.html',o=o,actions=acts,dce_items=dce_items,history=history)

    @app.route('/opportunity/<kind>/<int:item_id>/status',methods=['POST'])
    @login_required
    def opportunity_status(kind,item_id):
        kind=kind.upper()
        if kind=='GROW' and not current_plan_is_paid():
            return _deny_paid_feature('grow_status')
        if not can_access(KIND_TO_AREA.get(kind,'')):
            flash("Votre rôle ne donne pas accès à cette section."); return redirect(url_for('home'))
        new_status=request.form.get('status','').strip()
        if not new_status: return redirect(url_for('detail',kind=kind,item_id=item_id))
        from profitos.entities import current_entity_id
        c=cx(); eid=current_entity_id()
        if kind=='RECOVER':
            row=c.execute('SELECT * FROM invoices WHERE id=? AND entity_id IS ?',(item_id,eid)).fetchone()
            if not row: c.close(); abort(404)
            old=row['status']; c.execute('UPDATE invoices SET status=? WHERE id=? AND entity_id IS ?',(new_status,item_id,eid)); c.commit()
            entity_type='INVOICE'
        else:
            row=c.execute('SELECT * FROM opportunities WHERE id=? AND type=? AND entity_id IS ?',(item_id,kind,eid)).fetchone()
            if not row: c.close(); abort(404)
            old=row['status']; c.execute('UPDATE opportunities SET status=? WHERE id=? AND entity_id IS ?',(new_status,item_id,eid)); c.commit()
            entity_type='OPPORTUNITY'
        c.close()
        log_status_change(entity_type,item_id,kind,old,new_status)
        log_activity('STATUS_CHANGE',f'{kind} #{item_id} : {old} → {new_status}')
        flash('Statut mis à jour.')
        return redirect(url_for('detail',kind=kind,item_id=item_id))
