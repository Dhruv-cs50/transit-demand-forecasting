# Crowding test fixtures

`hourly_unconfirmed.csv` is **made up**. None of its rows come from BART, and its
rider counts mean nothing.

Its format is **unconfirmed**. It copies the assumptions under `source_contract` in
`configs/crowding.yaml`: no header row, then date, hour, origin, destination and
riders. Nobody has checked these assumptions against a real file yet.

Never add real BART rows here. If the real format turns out to be different, write
a new made-up file that copies it.
