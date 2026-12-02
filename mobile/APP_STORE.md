# App Store (iOS) — préparation de la soumission

Ce document complète `IOS.md`. Rien ici ne vaut publication ni validation par Apple.

## 1. Comptes et identifiants (à faire une seule fois)

1. Compte **Apple Developer Program** (99 $/an). Pour une société, Apple demande un numéro D-U-N-S : prévoir quelques jours.
2. Dans *Certificates, Identifiers & Profiles* : créer l'**App ID** `fr.profitos.app` et y cocher la capacité **Push Notifications**.
3. Dans **App Store Connect** : *Apps > + > Nouvelle app*, même bundle ID. Sans cette fiche, l'envoi TestFlight échoue.
4. *Utilisateurs et accès > Intégrations > Clés API* : créer une clé avec le rôle **Admin** (nécessaire à la signature automatique en CI). Noter *Key ID* et *Issuer ID*, télécharger le `.p8` (téléchargeable une seule fois).

## 2. Secrets GitHub pour TestFlight

| Secret | Contenu |
|---|---|
| `APPSTORE_API_KEY_ID` | Key ID de la clé API |
| `APPSTORE_API_ISSUER_ID` | Issuer ID |
| `APPSTORE_API_KEY_P8` | Contenu complet du fichier `.p8` (avec les lignes BEGIN/END) |
| `APPLE_TEAM_ID` | Team ID (10 caractères, visible dans le compte développeur) |

Lancer ensuite **Actions > Build ProfitOS iOS > Run workflow**, case *testflight* cochée. Le numéro de build (`CURRENT_PROJECT_VERSION`) est le numéro d'exécution GitHub : il augmente tout seul, comme Apple l'exige.

**Non vérifié** : ce job de signature n'a pas pu être exécuté depuis l'environnement où il a été écrit. Le premier lancement servira de test ; une erreur de signature se lit dans le journal de l'étape *Archive signed app*.

## 3. Ce qui est appliqué automatiquement au projet iOS

`scripts/patch_native.py ios` ajoute :
- `NSCameraUsageDescription` et `NSPhotoLibraryUsageDescription` (photo de justificatif ; sans ces textes Apple rejette la build) ;
- `ITSAppUsesNonExemptEncryption = false` (HTTPS uniquement, évite la question « conformité export » à chaque envoi) ;
- `UIBackgroundModes = remote-notification` ;
- `App/App.entitlements` avec `aps-environment = production` (notifications push).

## 4. Points de revue Apple à traiter AVANT de soumettre

- **Guideline 4.2 (fonctionnalité minimale)** : Apple refuse parfois les simples « sites dans une coque ». Arguments à mettre dans les notes de revue : photo de justificatif native, notifications push, connexion bancaire, usage professionnel quotidien. Les notifications push n'envoient encore rien côté serveur : tant que ce n'est pas branché, l'argument est plus faible.
- **Guideline 3.1.1 (achats)** : ProfitOS vend des abonnements via Stripe sur le web. Dans l'app iOS, afficher un bouton « S'abonner » ou un lien vers le paiement web peut entraîner un refus. Option la plus sûre : dans l'app, ne montrer aucun achat (l'utilisateur s'abonne sur le site, l'app ne fait que se connecter). L'app envoie désormais le suffixe `ProfitOSMobile` dans son User-Agent, ce qui permettra de masquer les écrans de paiement côté serveur. **Décision à prendre ; non implémentée.** À valider avec Apple (règles d'achat externe différentes selon le pays) ou un conseil.
- **Guideline 5.1.1(v) (suppression de compte)** : la route `/settings/delete-account` existe. Vérifier qu'elle est atteignable depuis les réglages dans l'app.
- **Politique de confidentialité** : URL publique `https://app.profitos.fr/politique-confidentialite` (page existante, sans connexion). La saisir dans App Store Connect. Le brouillon de `GOOGLE_PLAY.md` suggérait une autre URL : utiliser celle-ci.
- **Compte de démonstration** : Apple doit pouvoir se connecter. Créer un compte de test avec des données fictives et le fournir dans *Notes de revue*. Si la connexion exige un code envoyé par email, prévoir une alternative.
- **Connexion bancaire (Powens)** : indiquer dans les notes qu'elle est facultative et peut ne pas être testable par le relecteur.

## 5. Fiche App Store (brouillon)

- **Nom** : ProfitOS
- **Sous-titre** (30 car.) : Facturation et trésorerie PME
- **Catégorie** : Finance (secondaire : Productivité)
- **Description** : reprendre celle de `GOOGLE_PLAY.md`.
- **Mots-clés** : facturation, comptabilité, trésorerie, factures, PME, devis, notes de frais
- **Classification d'âge** : questionnaire Apple, a priori 4+.
- **Captures d'écran** : iPhone 6,9" (1320×2868) obligatoire, à produire sur l'app compilée.

## 6. « Confidentialité de l'app » (étiquettes nutritionnelles)

Données collectées, liées à l'identité, pas utilisées pour le suivi publicitaire : coordonnées (nom, email), informations financières, identifiants, données d'utilisation/diagnostic. À reporter dans App Store Connect en cohérence avec la politique de confidentialité.

## 7. Notifications push : ce qui manque

Le jeton enregistré sur iOS est un jeton **APNs brut**. Il faudra, côté serveur, une clé APNs (`.p8`, créée dans le compte développeur) et un envoi HTTP/2 vers APNs. Android passe par Firebase (FCM, `google-services.json`). Aucun envoi n'est implémenté.
