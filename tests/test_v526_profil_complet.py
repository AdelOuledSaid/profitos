"""v526 — Le profil entreprise dit ce qui lui manque, sur la page elle-même.

On remplissait, on croyait avoir fini, et c'est au refus de la première facture qu'on
apprenait qu'il manquait le SIRET ou la ville. La page porte maintenant son état :
ce qui manque pour facturer, nommé, ou la confirmation que tout y est.
"""
import pathlib

from tests.test_v421_invoice_compliance import (  # noqa: F401
    _no_boamp, app, _post, _flashes, _signup, _db, FULL_PROFILE)

ROOT = pathlib.Path(__file__).resolve().parents[1]
TPL = (ROOT / 'templates/company.html').read_text(encoding='utf-8')


def test_an_empty_profile_names_what_is_missing(app):
    client, org_id = _signup(app)
    page = client.get('/company').get_data(as_text=True)
    assert 'Il manque encore' in page
    for champ in ('SIRET', 'adresse', 'code postal'):
        assert champ in page, champ


def test_a_partial_profile_lists_only_the_remaining_fields(app):
    client, org_id = _signup(app)
    _post(client, '/company', {'name': 'Atelier Martin', 'city': 'Paris', 'legal_form': 'SAS'})
    page = client.get('/company').get_data(as_text=True)
    etat = page.split('pf-status', 1)[1].split('</div>', 1)[0]
    assert 'SIRET' in etat and 'adresse' in etat
    assert 'ville' not in etat, 'la ville est renseignée, elle ne doit plus être réclamée'
    assert 'nom' not in etat.replace('Nom de', ''), 'le nom est renseigné'


def test_a_complete_profile_says_so(app):
    client, org_id = _signup(app)
    _post(client, '/company', FULL_PROFILE)
    page = client.get('/company').get_data(as_text=True)
    assert 'Votre profil est complet' in page
    assert 'Il manque encore' not in page


def test_the_status_matches_what_really_blocks_issuing(app):
    """L'état affiché doit dire vrai. Un profil réduit au nom laisse préparer un brouillon
    — c'est voulu — mais l'émission, elle, est refusée tant que les mentions obligatoires
    manquent. Le libellé annonce donc l'émission, pas la saisie."""
    client, org_id = _signup(app)
    _post(client, '/company', {'name': 'Atelier Martin'})
    page = client.get('/company').get_data(as_text=True)
    assert 'avant de pouvoir émettre une facture' in page
    assert 'brouillons' in page, 'dire ce qui reste possible évite de croire au blocage total'
    assert client.get('/facturation/nouvelle').status_code == 200, \
        'la préparation d’un brouillon reste ouverte'

    inv = _post(client, '/facturation/nouvelle',
                {'client_name': 'Client Test', 'client_siren': '552100554',
                 'label_1': 'Prestation', 'qty_1': '1', 'price_1': '100', 'vat_1': '20'})
    assert inv.status_code in (302, 303)
    c = _db(org_id)
    inv_id = c.execute('SELECT MAX(id) FROM outgoing_invoices').fetchone()[0]
    c.close()
    _post(client, f'/facturation/{inv_id}/marquer-emise')
    c = _db(org_id)
    statut = c.execute('SELECT status FROM outgoing_invoices WHERE id=?', (inv_id,)).fetchone()[0]
    c.close()
    assert statut != 'sent', "l'émission doit être refusée tant que les mentions manquent"

    _post(client, '/company', FULL_PROFILE)
    assert 'Votre profil est complet' in client.get('/company').get_data(as_text=True)


def test_the_subtitle_no_longer_talks_about_public_markets():
    """La page décrit l'identité de l'entreprise : le fonctionnement du filtre des
    marchés publics n'y a pas sa place, et brouillait la seule chose à comprendre."""
    sous_titre = TPL.split('purchase-subtitle">', 1)[1].split('</p>', 1)[0]
    assert 'marchés publics' not in sous_titre
    assert 'factures' in sous_titre
