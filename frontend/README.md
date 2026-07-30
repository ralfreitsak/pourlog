# PourLog frontend

Installitav veebirakendus (PWA), mis kasutab PourLogi Python API-t.

## Käivitamine

1. Hoia Python backend esimeses terminalis töös:

   ```powershell
   py server.py
   ```

2. Ava see frontendi kaust VS Code'is ja käivita teises terminalis:

   ```powershell
   npm install
   npm run dev
   ```

3. Ava brauseris `http://localhost:3000`.

Rakendus kasutab vaikimisi API aadressi `http://127.0.0.1:4000`. Seda saab
muuta sisselogimisvaate ja profiili API seadetes.

## Äpina paigaldamine

Chrome'is või Edge'is ava veebirakendus ja vali aadressiriba paigaldusikoon või
rakenduse nupp **Paigalda äpp**. Telefonis vali brauseri menüüst **Lisa avakuvale**.
