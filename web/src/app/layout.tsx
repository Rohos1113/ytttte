import type { Metadata } from "next";
import "./globals.css";
import { Providers } from "./providers";
import { BrandScrub } from "@/components/brand-scrub";

/**
 * Ранняя синхронизация языка до гидратации (статический экспорт отдаёт HTML
 * на русском). Если в `vp-user-prefs` выбран `en`, помечаем `<html data-lang="en">`
 * и держим body скрытым CSS-правилом до `data-i18n-ready` — его ставит
 * I18nProvider, когда английские строки уже в DOM. Страховочный таймер снимает
 * шторку через 2.5 с, если что-то пошло не так, — страница не может остаться
 * невидимой. Для `ru` (и при любой ошибке) шторка не показывается.
 */
const I18N_BOOT_SCRIPT = `(function(){try{var d=document.documentElement;var raw=null;try{raw=window.localStorage.getItem("vp-user-prefs")}catch(e){}var p=null;try{p=raw?JSON.parse(raw):null}catch(e){}var lang=p&&p.lang==="en"?"en":"ru";d.setAttribute("data-lang",lang);d.lang=lang;if(lang==="en"){window.setTimeout(function(){d.setAttribute("data-i18n-ready","1")},2500)}else{d.setAttribute("data-i18n-ready","1")}}catch(e){try{document.documentElement.setAttribute("data-i18n-ready","1")}catch(_){}}})();`;

const I18N_BOOT_STYLE = `html[data-lang="en"]:not([data-i18n-ready]) body{visibility:hidden}`;

export const metadata: Metadata = {
  title: "VIA - видеостудия",
  description: "Нейросетевая видеостудия VIA: план → сценарий → видео → озвучка → публикация",
  icons: {
    icon: [
      { url: "/icon.svg", type: "image/svg+xml" },
    ],
    shortcut: "/icon.svg",
    apple: "/icon.svg",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="ru" suppressHydrationWarning className="dark">
      <head>
        <script dangerouslySetInnerHTML={{ __html: I18N_BOOT_SCRIPT }} />
        <style dangerouslySetInnerHTML={{ __html: I18N_BOOT_STYLE }} />
      </head>
      <body className="antialiased font-sans">
        <Providers>{children}</Providers>
        <BrandScrub />
      </body>
    </html>
  );
}
