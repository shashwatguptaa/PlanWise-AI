# PlanWise AI release review

Open site/index.html locally. The sample days work offline. Telegram and Calendar links go to real services. Preview the default commands with `python -m deploy.menu`. No token is required for preview.

## After approval

1. Review policy language, public Gmail address, backup handling and the deletion support process. Test on a disposable account. Back up the working Nginx config.
2. Deploy the application and restart the API and single Telegram poller. Run `python -m deploy.menu --apply` once in the configured environment. It merges default commands and hides /code. Separate language or chat menus can override defaults.
3. Copy only the seven site files into /var/www/planwise. Substitute the actual Azure hostname for CALENDAR_HOST in deploy/calendar.nginx.example. Validate with `sudo nginx -t` before reload. Confirm the four pages, stylesheet, theme script and logo return 200, the link form works and /docs, /openapi.json and /user/me return 404 externally. Keep SSH and firewall rules unchanged.
4. In Google Auth Platform check Branding, Audience, Data Access and Clients. Use PlanWise AI, a supported raster export of mark.svg, the support email and the public HTTPS homepage, /privacy.html and /terms.html. Keep the exact existing callback /integrations/google/callback. Check calendar.events.owned against the actual requested permissions. Prepare a demo of consent, schedule approval and disconnect.
5. Check domain ownership in Search Console before submission. A VM DNS label does not establish ownership of azure.com. If switching domains, configure DNS and TLS, update the landing page link, OAuth redirect configuration, Nginx hostname and Google client together. Test a new link before retiring the old address.
6. Obtain approval before changing the Google audience or submitting for verification. Publication alone does not verify the brand or sensitive scopes.

## References

- [Google production readiness](https://developers.google.com/identity/protocols/oauth2/production-readiness/policy-compliance)
- [GitHub Student Developer Pack](https://education.github.com/pack)
