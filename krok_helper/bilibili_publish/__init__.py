"""Bilibili submission (workflow step 7): upload, submit and manage archives.

Everything here uses the same web endpoints as the creator center page and the
cookies of a QR login: step 7's own, or step 1's when the user picks that account
(``account.py``); no client app keys are involved. The protocol
follows biliup (MIT, https://github.com/biliup/biliup).
"""
